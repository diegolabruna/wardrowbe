"""Friends: invite links, the friend list and ending a friendship.

A friend can ask whether a garment suits your wardrobe and gets only a verdict; your garments
stay hidden from them (see the shopping check).
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from app.database import DbSession
from app.models.friend import FriendInvite
from app.models.user import User
from app.services.friend_service import CannotFriendYourselfError, FriendService
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException
from app.utils.rate_limit import rate_limit_by_user

router = APIRouter(prefix="/friends", tags=["Friends"])

INVITES_PER_HOUR = 20


class FriendResponse(BaseModel):
    id: UUID
    display_name: str
    avatar_url: str | None = None
    since: datetime | None = None


class FriendInviteResponse(BaseModel):
    id: UUID
    token: str
    expires_at: datetime
    created_at: datetime

    @classmethod
    def of(cls, invite: FriendInvite) -> "FriendInviteResponse":
        return cls(
            id=invite.id,
            token=invite.token,
            expires_at=invite.expires_at,
            created_at=invite.created_at,
        )


class InviteTokenRequest(BaseModel):
    token: str = Field(..., min_length=1, max_length=100)


class InvitePreviewResponse(BaseModel):
    inviter: FriendResponse
    already_friends: bool
    own_invite: bool


def _invite_invalid() -> CodedHTTPException:
    return CodedHTTPException(
        status.HTTP_404_NOT_FOUND,
        "FRIEND_INVITE_INVALID",
        "This friend invite link is invalid, used or expired",
    )


@router.get("", response_model=list[FriendResponse])
async def list_friends(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[FriendResponse]:
    friends = await FriendService(db).list_friends(current_user)
    return [
        FriendResponse(
            id=f.user.id,
            display_name=f.user.display_name,
            avatar_url=f.user.avatar_url,
            since=f.since,
        )
        for f in friends
    ]


@router.delete("/{friend_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_friend(
    friend_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    if not await FriendService(db).remove(current_user, friend_id):
        raise CodedHTTPException(
            status.HTTP_404_NOT_FOUND, "FRIEND_NOT_FOUND", "This person is not your friend"
        )
    await db.commit()


@router.get("/invites", response_model=list[FriendInviteResponse])
async def list_invites(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[FriendInviteResponse]:
    invites = await FriendService(db).pending_invites(current_user)
    return [FriendInviteResponse.of(invite) for invite in invites]


@router.post("/invites", response_model=FriendInviteResponse, status_code=status.HTTP_201_CREATED)
async def create_invite(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> FriendInviteResponse:
    await rate_limit_by_user(
        current_user.id, "friend-invite", max_requests=INVITES_PER_HOUR, window_seconds=3600
    )
    invite = await FriendService(db).create_invite(current_user)
    await db.commit()
    return FriendInviteResponse.of(invite)


@router.delete("/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_invite(
    invite_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    if not await FriendService(db).cancel_invite(current_user, invite_id):
        raise CodedHTTPException(
            status.HTTP_404_NOT_FOUND, "FRIEND_INVITE_NOT_FOUND", "Invite not found"
        )
    await db.commit()


# The token travels in the body, not the path, so it stays out of access logs.
@router.post("/invites/preview", response_model=InvitePreviewResponse)
async def preview_invite(
    request: InviteTokenRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> InvitePreviewResponse:
    service = FriendService(db)
    invite = await service.open_invite(request.token)
    if invite is None:
        raise _invite_invalid()
    inviter = await db.get_one(User, invite.inviter_id)
    return InvitePreviewResponse(
        inviter=FriendResponse(
            id=inviter.id, display_name=inviter.display_name, avatar_url=inviter.avatar_url
        ),
        already_friends=await service.are_friends(current_user.id, inviter.id),
        own_invite=inviter.id == current_user.id,
    )


@router.post("/accept", response_model=FriendResponse)
async def accept_invite(
    request: InviteTokenRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> FriendResponse:
    service = FriendService(db)
    invite = await service.open_invite(request.token, for_update=True)
    if invite is None:
        raise _invite_invalid()
    try:
        inviter = await service.accept(invite, current_user)
    except CannotFriendYourselfError as e:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "CANNOT_FRIEND_YOURSELF",
            "This is your own invite link: send it to a friend",
        ) from e
    await db.commit()
    return FriendResponse(
        id=inviter.id, display_name=inviter.display_name, avatar_url=inviter.avatar_url
    )
