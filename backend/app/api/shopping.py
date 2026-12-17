"""Shopping check: photograph a garment in a shop and see what you already own like it.

The check can also be run for someone else, to decide on a present. For a family member it shows
what they own, as family already share their wardrobes. For a friend it gives only the verdict
and summary: the friend's garments, and how many there are, never reach the shopper.
"""

import logging
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from pydantic import BaseModel, computed_field
from sqlalchemy import select

from app.config import get_settings
from app.database import DbSession
from app.models.item import ClothingItem
from app.models.preference import UserPreference
from app.models.user import User
from app.services.ai_service import AIDisabledError, AIService, require_internal_ai
from app.services.friend_service import FriendService
from app.services.image_service import ImageService, ImageTooLargeError
from app.services.shopping_check_service import (
    GiftFor,
    NoGarmentDetectedError,
    ScoredItem,
    ShoppingCheckService,
)
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException, http_error
from app.utils.locale import language_name
from app.utils.rate_limit import rate_limit_by_user
from app.utils.signed_urls import sign_image_url, sign_optional
from app.utils.uploads import UploadTooLargeError, read_upload_within_limit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/shopping", tags=["Shopping"])

CHECKS_PER_MINUTE = 10


class OwnedItemRef(BaseModel):
    id: UUID
    type: str
    subtype: str | None = None
    name: str | None = None
    brand: str | None = None
    primary_color: str | None = None
    image_path: str
    thumbnail_path: str | None = None
    wear_count: int = 0
    last_worn_at: date | None = None

    @computed_field
    @property
    def image_url(self) -> str:
        return sign_image_url(self.image_path)

    @computed_field
    @property
    def thumbnail_url(self) -> str | None:
        return sign_optional(self.thumbnail_path)

    @classmethod
    def of(cls, item: ClothingItem) -> "OwnedItemRef":
        return cls(
            id=item.id,
            type=item.type,
            subtype=item.subtype,
            name=item.name,
            brand=item.brand,
            primary_color=item.primary_color,
            image_path=item.image_path,
            thumbnail_path=item.thumbnail_path,
            wear_count=item.wear_count or 0,
            last_worn_at=item.last_worn_at,
        )


class ShoppingMatch(BaseModel):
    item: OwnedItemRef
    similarity: int
    level: Literal["same", "similar", "different"]
    reason: str | None = None

    @classmethod
    def of(cls, scored: ScoredItem) -> "ShoppingMatch":
        return cls(
            item=OwnedItemRef.of(scored.item),
            similarity=scored.similarity,
            level=scored.level,
            reason=scored.reason,
        )


class DetectedGarment(BaseModel):
    type: str
    subtype: str | None = None
    primary_color: str | None = None
    colors: list[str] = []
    pattern: str | None = None
    material: str | None = None
    style: list[str] = []
    formality: str | None = None
    season: list[str] = []


Relation = Literal["family", "friend"]


class ShoppingRecipient(BaseModel):
    """Someone the shopper can check a present for."""

    id: UUID
    display_name: str
    avatar_url: str | None = None
    relation: Relation

    @classmethod
    def of(cls, user: User, relation: Relation) -> "ShoppingRecipient":
        return cls(
            id=user.id,
            display_name=user.display_name,
            avatar_url=user.avatar_url,
            relation=relation,
        )


class ShoppingCheckResponse(BaseModel):
    detected: DetectedGarment
    # Empty for a friend: their garments stay hidden from the shopper.
    matches: list[ShoppingMatch]
    pairs_with: list[OwnedItemRef]
    verdict: Literal["skip", "consider", "buy"]
    summary: str | None = None
    visual_check: bool
    # None for a friend whose wardrobe has garments; 0 still tells the shopper there was nothing
    # to compare with.
    wardrobe_size: int | None
    # Whose wardrobe was checked; None for the shopper's own.
    recipient: ShoppingRecipient | None = None


def _recipient_not_found() -> CodedHTTPException:
    return CodedHTTPException(
        status.HTTP_404_NOT_FOUND,
        "RECIPIENT_NOT_FOUND",
        "You can only check presents for your family and friends",
    )


async def resolve_recipient(
    db: DbSession, shopper: User, for_user_id: UUID | None
) -> tuple[User, ShoppingRecipient | None]:
    """Whose wardrobe to check, and how the shopper is related to them.

    Family comes first: someone who is both family and a friend gets the family view.
    """
    if for_user_id is None or for_user_id == shopper.id:
        return shopper, None
    other = await db.get(User, for_user_id)
    if other is None or not other.is_active:
        raise _recipient_not_found()
    if shopper.family_id is not None and other.family_id == shopper.family_id:
        return other, ShoppingRecipient.of(other, "family")
    if await FriendService(db).are_friends(shopper.id, other.id):
        return other, ShoppingRecipient.of(other, "friend")
    raise _recipient_not_found()


@router.get("/recipients", response_model=list[ShoppingRecipient])
async def shopping_recipients(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[ShoppingRecipient]:
    """Family members, then friends, that the shopper can check a present for."""
    recipients: list[ShoppingRecipient] = []
    if current_user.family_id is not None:
        members = await db.execute(
            select(User)
            .where(
                User.family_id == current_user.family_id,
                User.id != current_user.id,
                User.is_active.is_(True),
            )
            .order_by(User.display_name)
        )
        recipients = [ShoppingRecipient.of(m, "family") for m in members.scalars()]
    family_ids = {r.id for r in recipients}
    for friend in await FriendService(db).list_friends(current_user):
        if friend.user.id not in family_ids:
            recipients.append(ShoppingRecipient.of(friend.user, "friend"))
    return recipients


@router.post("/check", response_model=ShoppingCheckResponse)
async def shopping_check(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    image: UploadFile = File(..., description="Photo of the garment in the shop"),
    for_user_id: UUID | None = Form(
        None, description="Check a present for this family member or friend instead"
    ),
) -> ShoppingCheckResponse:
    """Compare a garment photographed in a shop with a wardrobe. Stores nothing."""
    try:
        require_internal_ai("vision")
    except AIDisabledError as e:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "AI_VISION_DISABLED", "AI vision is disabled"
        ) from e
    await rate_limit_by_user(
        current_user.id, "shopping-check", max_requests=CHECKS_PER_MINUTE, window_seconds=60
    )
    owner, recipient = await resolve_recipient(db, current_user, for_user_id)

    try:
        content = await read_upload_within_limit(image, get_settings().max_upload_size_mb)
    except UploadTooLargeError as e:
        raise http_error(status.HTTP_413_CONTENT_TOO_LARGE, e, "IMAGE_TOO_LARGE") from None

    images = ImageService()
    content_type = image.content_type or "application/octet-stream"
    ext = images.extension_for(image.filename, content_type)
    if not images.validate_image(content, content_type):
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "INVALID_IMAGE",
            "Invalid image file. Supported formats: JPEG, PNG, WebP, HEIC",
        )
    try:
        photo = images.to_ai_base64(content, ext)
    except ImageTooLargeError as e:
        raise http_error(status.HTTP_413_CONTENT_TOO_LARGE, e, "IMAGE_TOO_LARGE") from None
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_IMAGE") from None

    ai_endpoints = (
        await db.execute(
            select(UserPreference.ai_endpoints).where(UserPreference.user_id == current_user.id)
        )
    ).scalar_one_or_none()

    # The shopper's own AI settings and language: the check runs for them and they read it.
    service = ShoppingCheckService(db, AIService(endpoints=ai_endpoints), images)
    gift = (
        GiftFor(name=owner.display_name, private_wardrobe=recipient.relation == "friend")
        if recipient is not None
        else None
    )
    try:
        result = await service.check(
            owner, photo, language=language_name(current_user.locale), gift=gift
        )
    except NoGarmentDetectedError as e:
        raise CodedHTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "NO_GARMENT_DETECTED",
            "No garment could be recognised in the photo",
        ) from e
    except Exception as e:
        logger.error(f"Shopping check failed for user {current_user.id}: {e}")
        raise CodedHTTPException(
            status.HTTP_502_BAD_GATEWAY, "AI_UNREACHABLE", "The AI service could not be reached"
        ) from e

    tags = result.detected
    private = gift is not None and gift.private_wardrobe
    return ShoppingCheckResponse(
        detected=DetectedGarment(
            type=tags.type,
            subtype=tags.subtype,
            primary_color=tags.primary_color,
            colors=tags.colors,
            pattern=tags.pattern,
            material=tags.material,
            style=tags.style,
            formality=tags.formality,
            season=tags.season,
        ),
        matches=[] if private else [ShoppingMatch.of(m) for m in result.matches],
        pairs_with=[] if private else [OwnedItemRef.of(item) for item in result.pairs_with],
        verdict=result.verdict,
        summary=result.summary,
        visual_check=result.visual_check,
        wardrobe_size=None if private and result.wardrobe_size else result.wardrobe_size,
        recipient=recipient,
    )
