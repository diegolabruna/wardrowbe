"""Shopping check: attribute scoring, reply parsing and the /shopping/check endpoint."""

import json
from io import BytesIO
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from httpx import AsyncClient, Response
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.family import Family
from app.models.item import ClothingItem, ItemStatus
from app.models.user import User
from app.services.ai_service import AIService, ClothingTags
from app.services.image_service import ImageService
from app.services.shopping_check_service import (
    MAX_PHOTO_CANDIDATES,
    SAME_THRESHOLD,
    ScoredItem,
    attribute_score,
    color_similarity,
    comparable,
    default_verdict,
    parse_comparison,
)
from tests.friend_helpers import befriend, make_user

NAVY_SWEATER = ClothingTags(
    type="sweater",
    subtype="crew-neck",
    primary_color="navy",
    colors=["navy"],
    pattern="solid",
    material="wool",
    style=["classic"],
    formality="smart-casual",
)


def _owned(**fields) -> ClothingItem:
    defaults = {
        "id": uuid4(),
        "user_id": uuid4(),
        "type": "sweater",
        "image_path": "x.jpg",
        "colors": [],
        "style": [],
        "wear_count": 0,
    }
    return ClothingItem(**{**defaults, **fields})


class TestColorSimilarity:
    def test_same_colour_is_one(self):
        assert color_similarity("navy", "navy") == 1.0

    def test_aliases_count_as_the_same_colour(self):
        assert color_similarity("grey", "gray") == 1.0

    def test_neighbouring_colours_are_closer_than_distant_ones(self):
        assert color_similarity("navy", "blue") > color_similarity("navy", "red")
        assert color_similarity("white", "cream") > 0.6

    def test_unknown_or_missing_colours(self):
        assert color_similarity("navy", None) is None
        assert color_similarity("navy", "glitter-unicorn") == 0.0


class TestComparable:
    @pytest.mark.parametrize(
        ("new", "owned", "expected"),
        [
            ("sweater", "sweater", True),
            ("sweater", "shirt", True),  # both base tops
            ("sweater", "jeans", False),
            ("bag", "watch", False),  # accessories only match their own type
            ("bag", "bag", True),
            ("unknown", "jeans", True),
        ],
    )
    def test_role_rules(self, new, owned, expected):
        assert comparable(new, owned) is expected


class TestAttributeScore:
    def test_ranks_the_near_twin_first_and_skips_other_roles(self):
        twin = _owned(
            subtype="crew-neck",
            primary_color="navy",
            colors=["navy"],
            pattern="solid",
            material="wool",
            style=["classic"],
            formality="smart-casual",
        )
        red = _owned(primary_color="red", colors=["red"], pattern="solid", material="wool")
        navy_shirt = _owned(type="shirt", primary_color="navy", colors=["navy"])
        jeans = _owned(type="jeans", primary_color="navy", colors=["navy"])

        scores = {
            name: attribute_score(NAVY_SWEATER, item)
            for name, item in {
                "twin": twin,
                "red": red,
                "navy_shirt": navy_shirt,
                "jeans": jeans,
            }.items()
        }

        assert scores["twin"] == pytest.approx(1.0)
        assert scores["twin"] > scores["navy_shirt"] > 0
        assert scores["twin"] > scores["red"] > 0
        assert scores["jeans"] == 0.0

    def test_without_the_photo_check_a_match_is_never_the_same_piece(self):
        twin = ScoredItem(_owned(), attribute_score=1.0)
        assert twin.similarity == SAME_THRESHOLD - 1
        assert twin.level == "similar"

    def test_the_models_look_outweighs_the_tags(self):
        looks_different = ScoredItem(_owned(), attribute_score=1.0, visual_similarity=20)
        assert looks_different.similarity == 40
        assert looks_different.level == "different"


class TestParseComparison:
    def test_reads_a_fenced_answer(self):
        reply = (
            "Sure!\n```json\n"
            + json.dumps(
                {
                    "matches": [{"n": 1, "similarity": 92, "reason": "Same navy crew-neck"}],
                    "pairs_with": [3],
                    "verdict": "skip",
                    "summary": "You already own this.",
                }
            )
            + "\n```"
        )

        parsed = parse_comparison(reply, photo_count=2, list_range=range(3, 5))

        assert parsed["matches"] == {1: (92, "Same navy crew-neck")}
        assert parsed["pairs"] == [3]
        assert parsed["verdict"] == "skip"
        assert parsed["summary"] == "You already own this."

    def test_an_echoed_example_before_the_answer_is_skipped(self):
        example = '{"matches": [{"n": 1, "similarity": 85, "reason": "..."}], "verdict": "skip"}'
        answer = '{"matches": [{"n": 1, "similarity": 30}], "verdict": "buy"}'

        parsed = parse_comparison(
            f"Format: {example}. Answer: {answer}", photo_count=1, list_range=range(2, 2)
        )

        assert parsed["matches"] == {1: (30, None)}
        assert parsed["verdict"] == "buy"

    def test_drops_what_it_cannot_trust(self):
        reply = json.dumps(
            {
                "matches": [
                    {"n": 9, "similarity": 90},  # no such photo
                    {"n": "[2]", "similarity": "140%"},  # clamped
                    {"n": 2, "similarity": 10},  # duplicate, first wins
                    {"n": True, "similarity": 50},
                ],
                "pairs_with": [1, 4, 4, "5", 99],  # 1 is a photo, 99 is outside the list
                "verdict": "maybe",
            }
        )

        parsed = parse_comparison(reply, photo_count=2, list_range=range(3, 6))

        assert parsed["matches"] == {2: (100, None)}
        assert parsed["pairs"] == [4, 5]
        assert parsed["verdict"] is None

    def test_no_json_is_an_error(self):
        with pytest.raises(ValueError):
            parse_comparison("I cannot help with that.", photo_count=1, list_range=range(2, 3))


class TestDefaultVerdict:
    def test_thresholds(self):
        same = ScoredItem(_owned(), 1.0, visual_similarity=95)
        similar = ScoredItem(_owned(), 0.6, visual_similarity=60)

        assert default_verdict([same], pairs_count=3) == "skip"
        assert default_verdict([similar], pairs_count=3) == "consider"
        assert default_verdict([], pairs_count=0) == "consider"
        assert default_verdict([], pairs_count=None) == "buy"
        assert default_verdict([], pairs_count=2) == "buy"


# --- Endpoint ----------------------------------------------------------------------------


def _jpeg_bytes(color=(30, 40, 90), size=(300, 400)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


async def _make_item(db_session: AsyncSession, user: User, **overrides) -> ClothingItem:
    paths = await ImageService().process_and_store(
        user_id=user.id, image_data=_jpeg_bytes(), original_filename="test.jpg"
    )
    item = ClothingItem(
        user_id=user.id,
        image_path=paths["image_path"],
        medium_path=paths["medium_path"],
        thumbnail_path=paths["thumbnail_path"],
        image_hash=paths["image_hash"],
        **{"type": "sweater", "status": ItemStatus.ready, **overrides},
    )
    db_session.add(item)
    await db_session.commit()
    await db_session.refresh(item)
    return item


def _ai(tags: ClothingTags | None = None, reply: str | Exception | None = None):
    analyze = AsyncMock(return_value=tags or NAVY_SWEATER)
    if isinstance(reply, Exception):
        compare = AsyncMock(side_effect=reply)
    else:
        compare = AsyncMock(return_value=reply or '{"matches": [], "pairs_with": []}')
    return (
        patch.object(AIService, "analyze_tags_base64", analyze),
        patch.object(AIService, "complete_vision", compare),
        analyze,
        compare,
    )


async def _post(client: AsyncClient, headers, data: bytes | None = None, **file_overrides):
    filename = file_overrides.get("filename", "photo.jpg")
    content_type = file_overrides.get("content_type", "image/jpeg")
    return await client.post(
        "/api/v1/shopping/check",
        headers=headers,
        files={"image": (filename, data if data is not None else _jpeg_bytes(), content_type)},
    )


async def _item_count(db_session: AsyncSession, user: User) -> int:
    return (
        await db_session.execute(
            select(func.count()).select_from(ClothingItem).where(ClothingItem.user_id == user.id)
        )
    ).scalar_one()


class TestShoppingCheckEndpoint:
    @pytest.mark.asyncio
    async def test_reports_the_twin_what_it_pairs_with_and_stores_nothing(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        twin = await _make_item(
            db_session,
            test_user,
            subtype="crew-neck",
            primary_color="navy",
            colors=["navy"],
            pattern="solid",
            material="wool",
            name="Navy jumper",
        )
        # Most worn first, so the jeans are the first garment in the text list: number 2.
        jeans = await _make_item(
            db_session, test_user, type="jeans", primary_color="blue", colors=["blue"], wear_count=5
        )
        await _make_item(db_session, test_user, type="sneakers", primary_color="white")
        before = await _item_count(db_session, test_user)

        reply = json.dumps(
            {
                "matches": [{"n": 1, "similarity": 95, "reason": "Same sweater"}],
                "pairs_with": [2],
                "verdict": "skip",
                "summary": "You already have this navy sweater.",
            }
        )
        analyze_patch, compare_patch, _, compare = _ai(reply=reply)
        with analyze_patch, compare_patch:
            response = await _post(client, auth_headers)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["verdict"] == "skip"
        assert body["visual_check"] is True
        assert body["summary"] == "You already have this navy sweater."
        assert body["detected"]["type"] == "sweater"
        assert body["wardrobe_size"] == 3
        [match] = body["matches"]
        assert match["item"]["id"] == str(twin.id)
        assert match["level"] == "same"
        assert match["similarity"] >= 90
        assert match["reason"] == "Same sweater"
        assert match["item"]["thumbnail_url"]
        assert [item["id"] for item in body["pairs_with"]] == [str(jeans.id)]
        assert await _item_count(db_session, test_user) == before

        # The model saw the shop photo and the one owned photo, and only those.
        [call] = compare.await_args_list
        messages = call.args[0]
        images = [p for p in messages[1]["content"] if p["type"] == "image_url"]
        assert len(images) == 2
        assert "sweater" in messages[0]["content"]

    @pytest.mark.asyncio
    async def test_falls_back_to_the_tags_when_the_comparison_fails(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        await _make_item(
            db_session,
            test_user,
            subtype="crew-neck",
            primary_color="navy",
            colors=["navy"],
            pattern="solid",
            material="wool",
        )
        analyze_patch, compare_patch, _, _ = _ai(reply=RuntimeError("model fell over"))
        with analyze_patch, compare_patch:
            response = await _post(client, auth_headers)

        assert response.status_code == 200
        body = response.json()
        assert body["visual_check"] is False
        assert body["summary"] is None
        [match] = body["matches"]
        assert match["level"] == "similar"  # never "same" without a look at the photos
        assert body["verdict"] == "consider"

    @pytest.mark.asyncio
    async def test_an_empty_wardrobe_is_a_buy_without_a_second_call(
        self, client: AsyncClient, auth_headers
    ):
        analyze_patch, compare_patch, _, compare = _ai()
        with analyze_patch, compare_patch:
            response = await _post(client, auth_headers)

        assert response.status_code == 200
        body = response.json()
        assert body["matches"] == []
        assert body["verdict"] == "buy"
        assert body["visual_check"] is True
        compare.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_only_the_closest_items_are_sent_as_photos(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        for _ in range(MAX_PHOTO_CANDIDATES + 2):
            await _make_item(db_session, test_user, primary_color="navy", colors=["navy"])

        analyze_patch, compare_patch, _, compare = _ai()
        with analyze_patch, compare_patch:
            response = await _post(client, auth_headers)

        assert response.status_code == 200
        content = compare.await_args.args[0][1]["content"]
        assert len([p for p in content if p["type"] == "image_url"]) == MAX_PHOTO_CANDIDATES + 1

    @pytest.mark.asyncio
    async def test_other_users_and_archived_items_are_never_compared(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        other = User(
            id=uuid4(),
            external_id=f"other-{uuid4()}",
            email=f"other-{uuid4()}@example.com",
            display_name="Other",
            timezone="UTC",
            is_active=True,
            onboarding_completed=False,
        )
        db_session.add(other)
        await db_session.commit()
        await _make_item(db_session, other, primary_color="navy", colors=["navy"])
        await _make_item(
            db_session, test_user, primary_color="navy", colors=["navy"], is_archived=True
        )

        analyze_patch, compare_patch, _, compare = _ai()
        with analyze_patch, compare_patch:
            response = await _post(client, auth_headers)

        assert response.status_code == 200
        assert response.json()["wardrobe_size"] == 0
        compare.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_photo_with_no_garment_is_422(self, client: AsyncClient, auth_headers):
        analyze_patch, compare_patch, _, _ = _ai(tags=ClothingTags())
        with analyze_patch, compare_patch:
            response = await _post(client, auth_headers)

        assert response.status_code == 422
        assert response.json()["error_code"] == "NO_GARMENT_DETECTED"

    @pytest.mark.asyncio
    async def test_unreachable_ai_is_502(self, client: AsyncClient, auth_headers):
        with patch.object(
            AIService, "analyze_tags_base64", AsyncMock(side_effect=RuntimeError("down"))
        ):
            response = await _post(client, auth_headers)

        assert response.status_code == 502
        assert response.json()["error_code"] == "AI_UNREACHABLE"

    @pytest.mark.asyncio
    async def test_a_camera_capture_without_an_extension_is_accepted(
        self, client: AsyncClient, auth_headers
    ):
        analyze_patch, compare_patch, analyze, _ = _ai()
        with analyze_patch, compare_patch:
            response = await _post(client, auth_headers, filename="blob")

        assert response.status_code == 200
        analyze.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_not_an_image_is_400(self, client: AsyncClient, auth_headers):
        analyze_patch, compare_patch, analyze, _ = _ai()
        with analyze_patch, compare_patch:
            response = await _post(client, auth_headers, data=b"not a photo")

        assert response.status_code == 400
        analyze.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_vision_off_is_503(self, client: AsyncClient, auth_headers):
        analyze_patch, compare_patch, analyze, _ = _ai()
        with (
            patch.object(get_settings(), "ai_vision_enabled", False),
            patch.object(get_settings(), "ai_text_enabled", True),
            analyze_patch,
            compare_patch,
        ):
            response = await _post(client, auth_headers)

        assert response.status_code == 503
        analyze.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_is_rate_limited(self, client: AsyncClient, auth_headers):
        analyze_patch, compare_patch, _, _ = _ai()
        with analyze_patch, compare_patch:
            codes = [(await _post(client, auth_headers)).status_code for _ in range(11)]

        assert codes[:10] == [200] * 10
        assert codes[10] == 429

    @pytest.mark.asyncio
    async def test_requires_auth(self, client: AsyncClient):
        response = await _post(client, {})

        assert response.status_code in (401, 403)


# --- Checking a present for family or a friend -------------------------------------------


async def _post_for(client: AsyncClient, headers, recipient_id) -> Response:
    return await client.post(
        "/api/v1/shopping/check",
        headers=headers,
        files={"image": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
        data={"for_user_id": str(recipient_id)},
    )


async def _family(db_session: AsyncSession, *users: User) -> Family:
    family = Family(name="Casa", created_by=users[0].id, invite_code=uuid4().hex[:12].upper())
    db_session.add(family)
    await db_session.flush()
    for user in users:
        user.family_id = family.id
    await db_session.commit()
    return family


GIFT_REPLY = json.dumps(
    {
        "matches": [{"n": 1, "similarity": 92, "reason": "Her navy Zara jumper"}],
        "pairs_with": [2],
        "verdict": "skip",
        "summary": "Ya tiene algo que cumple la misma función.",
    }
)


class TestShoppingForSomeoneElse:
    @pytest.mark.asyncio
    async def test_lists_family_first_then_friends_once_each(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        mama, _ = await make_user(db_session, "Mamá")
        primo, primo_headers = await make_user(db_session, "Primo")
        ana, ana_headers = await make_user(db_session, "Ana")
        await _family(db_session, test_user, mama, primo)
        await befriend(client, auth_headers, ana_headers)
        await befriend(client, auth_headers, primo_headers)  # family and friend: listed as family

        response = await client.get("/api/v1/shopping/recipients", headers=auth_headers)

        assert response.status_code == 200
        assert [(r["display_name"], r["relation"]) for r in response.json()] == [
            ("Mamá", "family"),
            ("Primo", "family"),
            ("Ana", "friend"),
        ]
        assert str(test_user.id) not in {r["id"] for r in response.json()}

    @pytest.mark.asyncio
    async def test_a_friend_gets_the_verdict_and_never_the_garments(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        test_user.locale = "es"
        ana, ana_headers = await make_user(db_session, "Ana", locale="en")
        await befriend(client, ana_headers, auth_headers)
        await _make_item(
            db_session, ana, subtype="crew-neck", primary_color="navy", colors=["navy"], name="Zara"
        )
        await _make_item(db_session, ana, type="jeans", primary_color="blue", colors=["blue"])
        await _make_item(db_session, test_user, primary_color="navy", colors=["navy"])

        analyze_patch, compare_patch, _, compare = _ai(reply=GIFT_REPLY)
        with analyze_patch, compare_patch:
            response = await _post_for(client, auth_headers, ana.id)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["recipient"] == {
            "id": str(ana.id),
            "display_name": "Ana",
            "avatar_url": None,
            "relation": "friend",
        }
        assert body["verdict"] == "skip"
        assert body["summary"] == "Ya tiene algo que cumple la misma función."
        assert body["matches"] == []
        assert body["pairs_with"] == []
        assert body["wardrobe_size"] is None
        assert "Zara" not in response.text

        # Ana's sweater was compared, not the shopper's, as a present, in the shopper's language,
        # and the model was told to keep her garments out of what it writes.
        system, content = (m["content"] for m in compare.await_args.args[0])
        assert "present for Ana" in system
        assert "NOT allowed to know what Ana owns" in system
        assert "Spanish" in system
        assert "<<" not in system
        assert any("Zara" in p.get("text", "") for p in content)

    @pytest.mark.asyncio
    async def test_a_friend_with_an_empty_wardrobe_says_so(
        self, client: AsyncClient, db_session: AsyncSession, auth_headers
    ):
        ana, ana_headers = await make_user(db_session, "Ana")
        await befriend(client, auth_headers, ana_headers)

        analyze_patch, compare_patch, _, compare = _ai()
        with analyze_patch, compare_patch:
            response = await _post_for(client, auth_headers, ana.id)

        assert response.status_code == 200
        assert response.json()["wardrobe_size"] == 0
        compare.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_family_sees_what_the_other_person_owns(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        mama, _ = await make_user(db_session, "Mamá")
        await _family(db_session, test_user, mama)
        twin = await _make_item(
            db_session, mama, subtype="crew-neck", primary_color="navy", colors=["navy"]
        )
        jeans = await _make_item(
            db_session, mama, type="jeans", primary_color="blue", colors=["blue"], wear_count=3
        )
        before = await _item_count(db_session, mama)

        analyze_patch, compare_patch, _, compare = _ai(reply=GIFT_REPLY)
        with analyze_patch, compare_patch:
            response = await _post_for(client, auth_headers, mama.id)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["recipient"]["relation"] == "family"
        assert body["wardrobe_size"] == 2
        [match] = body["matches"]
        assert match["item"]["id"] == str(twin.id)
        assert match["reason"] == "Her navy Zara jumper"
        assert match["item"]["thumbnail_url"]
        assert [item["id"] for item in body["pairs_with"]] == [str(jeans.id)]
        assert await _item_count(db_session, mama) == before

        system = compare.await_args.args[0][0]["content"]
        assert "present for Mamá" in system
        assert "NOT allowed" not in system

    @pytest.mark.asyncio
    async def test_strangers_and_former_friends_are_refused_before_any_ai_call(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        stranger, _ = await make_user(db_session, "Desconocido")
        ana, ana_headers = await make_user(db_session, "Ana")
        await befriend(client, auth_headers, ana_headers)
        await client.delete(f"/api/v1/friends/{test_user.id}", headers=ana_headers)

        analyze_patch, compare_patch, analyze, _ = _ai()
        with analyze_patch, compare_patch:
            responses = [
                await _post_for(client, auth_headers, user_id)
                for user_id in (stranger.id, ana.id, uuid4())
            ]

        assert [r.status_code for r in responses] == [404, 404, 404]
        assert {r.json()["error_code"] for r in responses} == {"RECIPIENT_NOT_FOUND"}
        analyze.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_family_member_who_left_is_refused(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        mama, _ = await make_user(db_session, "Mamá")
        await _family(db_session, test_user, mama)
        mama.family_id = None
        await db_session.commit()

        analyze_patch, compare_patch, _, _ = _ai()
        with analyze_patch, compare_patch:
            response = await _post_for(client, auth_headers, mama.id)

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_your_own_id_is_a_normal_check(
        self, client: AsyncClient, test_user, auth_headers
    ):
        analyze_patch, compare_patch, _, _ = _ai()
        with analyze_patch, compare_patch:
            response = await _post_for(client, auth_headers, test_user.id)

        assert response.status_code == 200
        assert response.json()["recipient"] is None
        assert response.json()["wardrobe_size"] == 0
