"""Shopping check: "do I already own something like this?" for a photo taken in a shop.

The photo is never stored. It goes through two vision calls:

1. The same structured tagging every wardrobe item gets, so the new garment can be compared
   with the wardrobe on type, colour, pattern, material, style and formality.
2. One comparison call that sees the new photo next to the closest owned items (picked by
   those attributes) and a text list of the rest of the wardrobe, and answers how close each
   owned item is, what the new garment would pair with and whether it is worth buying.

When the second call fails the check still answers from the attribute scores alone, flagged
with visual_check=False, so a flaky model never leaves the shopper without an answer.

The wardrobe can belong to someone else: a family member or a friend the shopper is buying a
present for. Then the comparison judges the garment as a present for them, and for a friend it is
told to keep their garments out of the summary, since the shopper only gets the verdict.
"""

import asyncio
import json
import logging
import math
import re
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.models.user import User
from app.services.ai_service import AIService, ClothingTags, image_part
from app.services.image_service import ImageService
from app.utils.garment_vocabulary import COLOR_HEX, FORMALITY, ITEM_ROLE, normalize_color
from app.utils.locale import language_name
from app.utils.prompts import load_prompt

logger = logging.getLogger(__name__)

SHOPPING_PROMPT = load_prompt("shopping_check")
GIFT_PROMPT = load_prompt("shopping_gift")
# Added to the gift prompt when the shopper may not learn what the recipient owns.
PRIVATE_WARDROBE_RULE = """5. The shopper is NOT allowed to know what <<RECIPIENT>> owns. Neither the summary nor any reason
   may name, describe, count or list a garment they own: no types, colours, brands, patterns or
   names of their garments. Explain the verdict only in general terms, for example that they
   already have something that does the same job, that it suits or departs from their style, or
   that it goes with much of what they wear."""
MAX_RECIPIENT_NAME_LENGTH = 60

# Owned items shown to the model as photos. Each one costs image tokens on every check.
MAX_PHOTO_CANDIDATES = 6
# Owned items offered as text for "what would it go with".
MAX_PAIRING_CANDIDATES = 40
# Attribute score (0-1) an owned item needs before it is worth a photo slot.
MIN_ATTRIBUTE_SCORE = 0.35
# Matches below this final similarity are not reported at all.
MIN_REPORTED_SIMILARITY = 40
MAX_REPORTED_MATCHES = 5
MAX_PAIRS = 5
# How much the model's visual judgement weighs against the attribute score.
VISUAL_WEIGHT = 0.75

SAME_THRESHOLD = 80
SIMILAR_THRESHOLD = 55

MAX_REASON_LENGTH = 300
MAX_SUMMARY_LENGTH = 600

Verdict = Literal["skip", "consider", "buy"]
MatchLevel = Literal["same", "similar", "different"]
VERDICTS: frozenset[str] = frozenset({"skip", "consider", "buy"})

# Attribute weights, summing to 1.
WEIGHTS = {
    "type": 0.35,
    "subtype": 0.10,
    "color": 0.25,
    "pattern": 0.12,
    "material": 0.08,
    "style": 0.05,
    "formality": 0.05,
}


class NoGarmentDetectedError(Exception):
    """The vision model found nothing it could describe as a garment in the photo."""


@dataclass(frozen=True)
class GiftFor:
    """The wardrobe being checked belongs to someone the shopper is buying for."""

    name: str
    # A friend's garments stay hidden from the shopper, so the summary must not describe them.
    private_wardrobe: bool


def prompt_name(name: str) -> str:
    """A display name made safe to drop into the prompt: one short line, no markup."""
    cleaned = re.sub(r"[\s<>{}\[\]\"`]+", " ", name).strip()[:MAX_RECIPIENT_NAME_LENGTH].strip()
    return cleaned or "the recipient"


def comparison_prompt(detected: ClothingTags, language: str, gift: GiftFor | None) -> str:
    if gift is None:
        template = SHOPPING_PROMPT
    else:
        rule = PRIVATE_WARDROBE_RULE if gift.private_wardrobe else ""
        template = GIFT_PROMPT.replace("<<PRIVACY_RULE>>", rule).replace(
            "<<RECIPIENT>>", prompt_name(gift.name)
        )
    return template.replace("<<NEW_DESCRIPTION>>", describe_tags(detected)).replace(
        "<<LANGUAGE>>", language
    )


@dataclass
class ScoredItem:
    item: ClothingItem
    attribute_score: float
    visual_similarity: int | None = None
    reason: str | None = None

    @property
    def similarity(self) -> int:
        attribute = self.attribute_score * 100
        if self.visual_similarity is None:
            # Tags alone cannot tell two navy sweaters apart, so without the model's look at both
            # photos an item is at most "similar", never "the same piece".
            return min(round(attribute), SAME_THRESHOLD - 1)
        return round(VISUAL_WEIGHT * self.visual_similarity + (1 - VISUAL_WEIGHT) * attribute)

    @property
    def level(self) -> MatchLevel:
        return match_level(self.similarity)


@dataclass
class ShoppingCheckResult:
    detected: ClothingTags
    matches: list[ScoredItem]
    pairs_with: list[ClothingItem]
    verdict: Verdict
    summary: str | None
    visual_check: bool
    wardrobe_size: int
    candidates: list[ScoredItem] = field(default_factory=list)


def match_level(similarity: int) -> MatchLevel:
    if similarity >= SAME_THRESHOLD:
        return "same"
    if similarity >= SIMILAR_THRESHOLD:
        return "similar"
    return "different"


# --- Colour distance -------------------------------------------------------------------------


def _hex_to_lab(hex_value: str) -> tuple[float, float, float]:
    hex_value = hex_value.lstrip("#")
    rgb = [int(hex_value[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    r, g, b = linear
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def color_similarity(a: str | None, b: str | None) -> float | None:
    """0-1 closeness of two colour names; None when either is unknown.

    Uses the vocabulary's hex swatches, so navy and blue land closer than navy and red.
    """
    if not a or not b:
        return None
    a, b = normalize_color(a) or a, normalize_color(b) or b
    if a == b:
        return 1.0
    if a not in COLOR_HEX or b not in COLOR_HEX:
        return 0.0
    delta_e = math.dist(_hex_to_lab(COLOR_HEX[a]), _hex_to_lab(COLOR_HEX[b]))
    # Delta E around 50 or more is a clearly different colour.
    return max(0.0, 1 - delta_e / 50)


def _palette_similarity(new_colors: list[str], owned_colors: list[str]) -> float | None:
    if not new_colors or not owned_colors:
        return None
    # Each new colour finds its closest owned colour; the mean says how well the palettes overlap.
    best = [max((color_similarity(c, o) or 0.0) for o in owned_colors) for c in new_colors]
    return sum(best) / len(best)


# --- Attribute scoring -----------------------------------------------------------------------


def _role(item_type: str | None) -> str | None:
    return ITEM_ROLE.get((item_type or "").lower())


def comparable(new_type: str, owned_type: str | None) -> bool:
    """Whether an owned item could be a stand-in for the new one at all.

    Same type always is. Otherwise the two must fill the same body role (a shirt and a tee are
    both base tops), except accessories, where a bag is never a stand-in for a watch.
    """
    if new_type == "unknown":
        return True
    if owned_type == new_type:
        return True
    role = _role(new_type)
    return role is not None and role != "accessory" and role == _role(owned_type)


def _equal_or_half(a: str | None, b: str | None) -> float:
    if not a or not b:
        return 0.5
    return 1.0 if a.lower() == b.lower() else 0.0


def _overlap(a: list[str] | None, b: list[str] | None) -> float:
    if not a or not b:
        return 0.5
    set_a, set_b = set(a), set(b)
    return len(set_a & set_b) / len(set_a | set_b)


def _formality_closeness(a: str | None, b: str | None) -> float:
    if a not in FORMALITY or b not in FORMALITY:
        return 0.5
    return 1 - abs(FORMALITY.index(a) - FORMALITY.index(b)) / (len(FORMALITY) - 1)


def attribute_score(new: ClothingTags, owned: ClothingItem) -> float:
    """0-1 likeness of an owned item to the new garment on its tags. 0 when not comparable."""
    if not comparable(new.type, owned.type):
        return 0.0

    if new.type == "unknown":
        type_score = 0.3
    elif owned.type == new.type:
        type_score = 1.0
    else:
        type_score = 0.5

    primary = color_similarity(new.primary_color, owned.primary_color)
    palette = _palette_similarity(new.colors, list(owned.colors or []))
    if primary is None and palette is None:
        color_score = 0.5
    elif primary is None:
        color_score = palette
    elif palette is None:
        color_score = primary
    else:
        color_score = 0.7 * primary + 0.3 * palette

    scores = {
        "type": type_score,
        "subtype": _equal_or_half(new.subtype, owned.subtype),
        "color": color_score,
        "pattern": _equal_or_half(new.pattern, owned.pattern),
        "material": _equal_or_half(new.material, owned.material),
        "style": _overlap(new.style, list(owned.style or [])),
        "formality": _formality_closeness(new.formality, owned.formality),
    }
    return round(sum(WEIGHTS[key] * value for key, value in scores.items()), 4)


def describe_tags(tags: ClothingTags) -> str:
    parts = [f"{tags.subtype} ({tags.type})" if tags.subtype else tags.type]
    if len(tags.colors) > 1:
        parts.append("colors: " + ", ".join(tags.colors))
    elif tags.primary_color:
        parts.append(tags.primary_color)
    for value in (tags.pattern, tags.material, tags.formality):
        if value:
            parts.append(value)
    if tags.style:
        parts.append("style: " + ", ".join(tags.style))
    return " | ".join(parts)


def describe_item(item: ClothingItem) -> str:
    parts = [f"{item.subtype} ({item.type})" if item.subtype else item.type]
    colors = list(item.colors or [])
    if len(colors) > 1:
        parts.append("colors: " + ", ".join(colors))
    elif item.primary_color:
        parts.append(item.primary_color)
    if item.pattern and item.pattern != "solid":
        parts.append(item.pattern)
    for value in (item.material, item.formality):
        if value:
            parts.append(value)
    if item.name:
        # Names are free text typed by the user; keep them short and on one line.
        parts.insert(0, json.dumps(item.name[:60], ensure_ascii=False))
    return " | ".join(parts)


def default_verdict(matches: list[ScoredItem], pairs_count: int | None) -> Verdict:
    """The verdict when the model gave none. pairs_count is None when pairing was never judged."""
    top = max((m.similarity for m in matches), default=0)
    if top >= SAME_THRESHOLD:
        return "skip"
    if top >= SIMILAR_THRESHOLD:
        return "consider"
    if pairs_count == 0:
        return "consider"
    return "buy"


# --- Model reply parsing ---------------------------------------------------------------------


def _json_objects(text: str):
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            yield value


def parse_comparison(text: str, photo_count: int, list_range: range) -> dict:
    """Read the comparison reply into {"matches": {n: (similarity, reason)}, "pairs": [n],
    "verdict": str | None, "summary": str | None}. Unusable parts are dropped, never guessed."""
    data: dict | None = None
    for candidate in _json_objects(text):
        if any(key in candidate for key in ("matches", "verdict", "pairs_with")):
            data = candidate
            # The last object that looks like an answer wins, so an echoed example before the
            # real answer is skipped.
    if data is None:
        raise ValueError("No JSON answer in the comparison reply")

    matches: dict[int, tuple[int, str | None]] = {}
    for entry in data.get("matches") or []:
        if not isinstance(entry, dict):
            continue
        n = _as_int(entry.get("n"))
        similarity = _as_int(entry.get("similarity"))
        if n is None or similarity is None or not 1 <= n <= photo_count or n in matches:
            continue
        reason = entry.get("reason")
        reason = reason.strip()[:MAX_REASON_LENGTH] if isinstance(reason, str) else None
        matches[n] = (max(0, min(100, similarity)), reason or None)

    pairs: list[int] = []
    for raw in data.get("pairs_with") or []:
        n = _as_int(raw)
        if n is not None and n in list_range and n not in pairs:
            pairs.append(n)

    verdict = data.get("verdict")
    verdict = verdict.strip().lower() if isinstance(verdict, str) else None
    summary = data.get("summary")
    summary = summary.strip()[:MAX_SUMMARY_LENGTH] if isinstance(summary, str) else None
    return {
        "matches": matches,
        "pairs": pairs[:MAX_PAIRS],
        "verdict": verdict if verdict in VERDICTS else None,
        "summary": summary or None,
    }


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return round(value)
    if isinstance(value, str):
        match = re.fullmatch(r"\s*\[?(\d{1,3})\]?\s*%?\s*", value)
        return int(match.group(1)) if match else None
    return None


# --- Service ---------------------------------------------------------------------------------


class ShoppingCheckService:
    def __init__(self, db: AsyncSession, ai: AIService, images: ImageService | None = None):
        self.db = db
        self.ai = ai
        self.images = images or ImageService()

    async def _wardrobe(self, user: User) -> list[ClothingItem]:
        result = await self.db.execute(
            select(ClothingItem).where(
                and_(
                    ClothingItem.user_id == user.id,
                    ClothingItem.status == ItemStatus.ready,
                    ClothingItem.is_archived.is_(False),
                )
            )
        )
        return list(result.scalars().all())

    def _owned_photo(self, item: ClothingItem) -> str | None:
        for path in (item.thumbnail_path, item.medium_path, item.image_path):
            if not path:
                continue
            try:
                return self.images.stored_base64(path)
            except Exception as e:  # a missing or unreadable file just drops this photo
                logger.warning(f"Shopping check skipped a photo for item {item.id}: {e}")
        return None

    async def check(
        self,
        owner: User,
        photo_base64: str,
        *,
        language: str | None = None,
        gift: GiftFor | None = None,
    ) -> ShoppingCheckResult:
        """Check the photo against owner's wardrobe.

        language is the one the shopper reads, the owner's when not given. gift is set when the
        owner is someone else the shopper is buying for.
        """
        detected = await self.ai.analyze_tags_base64(photo_base64)
        if not detected.has_content():
            raise NoGarmentDetectedError("No garment found in the photo")

        wardrobe = await self._wardrobe(owner)
        scored = [ScoredItem(item, attribute_score(detected, item)) for item in wardrobe]
        scored.sort(key=lambda s: (s.attribute_score, s.item.wear_count or 0), reverse=True)
        shortlist = [s for s in scored if s.attribute_score >= MIN_ATTRIBUTE_SCORE][
            :MAX_PHOTO_CANDIDATES
        ]

        # The new garment pairs with what fills a different role; same-role items compete with it.
        new_role = _role(detected.type)
        shortlisted_ids = {s.item.id for s in shortlist}
        pairing_pool = sorted(
            (
                item
                for item in wardrobe
                if item.id not in shortlisted_ids
                and (new_role is None or _role(item.type) != new_role)
            ),
            key=lambda item: (
                item.wear_count or 0,
                item.created_at.timestamp() if item.created_at else 0,
            ),
            reverse=True,
        )[:MAX_PAIRING_CANDIDATES]

        photos: list[tuple[ScoredItem, str]] = []
        loaded = await asyncio.gather(
            *(asyncio.to_thread(self._owned_photo, s.item) for s in shortlist)
        )
        for candidate, photo in zip(shortlist, loaded, strict=True):
            if photo is not None:
                photos.append((candidate, photo))

        comparison: dict | None = None
        if photos or pairing_pool:
            try:
                system = comparison_prompt(detected, language or language_name(owner.locale), gift)
                comparison = await self._compare(system, photo_base64, photos, pairing_pool)
            except Exception as e:
                logger.warning(f"Shopping check comparison failed, using attribute scores: {e}")

        pairs_with: list[ClothingItem] = []
        if comparison is not None:
            for n, (similarity, reason) in comparison["matches"].items():
                candidate = photos[n - 1][0]
                candidate.visual_similarity = similarity
                candidate.reason = reason
            first_listed = len(photos) + 1
            pairs_with = [pairing_pool[n - first_listed] for n in comparison["pairs"]]

        # A shortlisted item whose photo the model never saw still counts on its attributes.
        matches = sorted(shortlist, key=lambda s: s.similarity, reverse=True)
        matches = [m for m in matches if m.similarity >= MIN_REPORTED_SIMILARITY]
        matches = matches[:MAX_REPORTED_MATCHES]

        verdict: Verdict | None = comparison["verdict"] if comparison else None
        if verdict is None:
            judged_pairs = comparison is not None and bool(pairing_pool)
            verdict = default_verdict(matches, len(pairs_with) if judged_pairs else None)

        return ShoppingCheckResult(
            detected=detected,
            matches=matches,
            pairs_with=pairs_with,
            verdict=verdict,
            summary=comparison["summary"] if comparison else None,
            # True when the model compared the photos, or when there was no photo to compare.
            visual_check=not photos or (comparison is not None and bool(comparison["matches"])),
            wardrobe_size=len(wardrobe),
            candidates=shortlist,
        )

    async def _compare(
        self,
        system: str,
        photo_base64: str,
        photos: list[tuple[ScoredItem, str]],
        pairing_pool: list[ClothingItem],
    ) -> dict:
        content: list[dict] = [{"type": "text", "text": "NEW (in the shop):"}]
        content.append(image_part(photo_base64))
        for n, (candidate, photo) in enumerate(photos, 1):
            content.append({"type": "text", "text": f"[{n}] {describe_item(candidate.item)}"})
            content.append(image_part(photo))
        first_listed = len(photos) + 1
        if pairing_pool:
            lines = [
                f"[{n}] {describe_item(item)}" for n, item in enumerate(pairing_pool, first_listed)
            ]
            content.append(
                {"type": "text", "text": "OTHER GARMENTS THEY OWN:\n" + "\n".join(lines)}
            )
        else:
            content.append({"type": "text", "text": "OTHER GARMENTS THEY OWN: (none)"})

        messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
        reply = await self.ai.complete_vision(messages, "shopping comparison")
        return parse_comparison(
            reply, len(photos), range(first_listed, first_listed + len(pairing_pool))
        )


__all__ = [
    "GiftFor",
    "NoGarmentDetectedError",
    "ScoredItem",
    "ShoppingCheckResult",
    "ShoppingCheckService",
    "attribute_score",
    "color_similarity",
    "comparable",
    "comparison_prompt",
    "default_verdict",
    "match_level",
    "parse_comparison",
]
