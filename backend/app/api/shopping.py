"""Shopping check: photograph a garment in a shop and see what you already own like it."""

import logging
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile, status
from pydantic import BaseModel, computed_field
from sqlalchemy import select

from app.config import get_settings
from app.database import DbSession
from app.models.item import ClothingItem
from app.models.preference import UserPreference
from app.models.user import User
from app.services.ai_service import AIDisabledError, AIService, require_internal_ai
from app.services.image_service import ImageService, ImageTooLargeError
from app.services.shopping_check_service import (
    NoGarmentDetectedError,
    ScoredItem,
    ShoppingCheckService,
)
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException, http_error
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


class ShoppingCheckResponse(BaseModel):
    detected: DetectedGarment
    matches: list[ShoppingMatch]
    pairs_with: list[OwnedItemRef]
    verdict: Literal["skip", "consider", "buy"]
    summary: str | None = None
    visual_check: bool
    wardrobe_size: int


@router.post("/check", response_model=ShoppingCheckResponse)
async def shopping_check(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    image: UploadFile = File(..., description="Photo of the garment in the shop"),
) -> ShoppingCheckResponse:
    """Compare a garment photographed in a shop with the wardrobe. Stores nothing."""
    try:
        require_internal_ai("vision")
    except AIDisabledError as e:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "AI_VISION_DISABLED", "AI vision is disabled"
        ) from e
    await rate_limit_by_user(
        current_user.id, "shopping-check", max_requests=CHECKS_PER_MINUTE, window_seconds=60
    )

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

    service = ShoppingCheckService(db, AIService(endpoints=ai_endpoints), images)
    try:
        result = await service.check(current_user, photo)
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
        matches=[ShoppingMatch.of(m) for m in result.matches],
        pairs_with=[OwnedItemRef.of(item) for item in result.pairs_with],
        verdict=result.verdict,
        summary=result.summary,
        visual_check=result.visual_check,
        wardrobe_size=result.wardrobe_size,
    )
