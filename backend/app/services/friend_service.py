"""Friendships and the single-use invite links that create them."""

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.friend import FriendInvite, Friendship
from app.models.user import User

INVITE_TTL = timedelta(days=7)


class CannotFriendYourselfError(Exception):
    """The invite link was opened by the person who created it."""


@dataclass
class Friend:
    user: User
    since: datetime


def ordered_pair(a: UUID, b: UUID) -> tuple[UUID, UUID]:
    return (a, b) if a < b else (b, a)


class FriendService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def list_friends(self, user: User) -> list[Friend]:
        rows = await self.db.execute(
            select(User, Friendship.created_at)
            .join(
                Friendship,
                or_(
                    and_(Friendship.user_a_id == user.id, Friendship.user_b_id == User.id),
                    and_(Friendship.user_b_id == user.id, Friendship.user_a_id == User.id),
                ),
            )
            .where(User.is_active.is_(True))
            .order_by(User.display_name)
        )
        return [Friend(user=friend, since=since) for friend, since in rows.all()]

    async def are_friends(self, a: UUID, b: UUID) -> bool:
        if a == b:
            return False
        first, second = ordered_pair(a, b)
        result = await self.db.execute(
            select(Friendship.id).where(
                Friendship.user_a_id == first, Friendship.user_b_id == second
            )
        )
        return result.scalar_one_or_none() is not None

    async def remove(self, user: User, friend_id: UUID) -> bool:
        if friend_id == user.id:
            return False
        first, second = ordered_pair(user.id, friend_id)
        result = await self.db.execute(
            delete(Friendship)
            .where(Friendship.user_a_id == first, Friendship.user_b_id == second)
            .returning(Friendship.id)
        )
        return result.scalar_one_or_none() is not None

    async def create_invite(self, inviter: User) -> FriendInvite:
        invite = FriendInvite(
            inviter_id=inviter.id,
            token=secrets.token_urlsafe(32),
            expires_at=datetime.now(UTC) + INVITE_TTL,
        )
        self.db.add(invite)
        await self.db.flush()
        await self.db.refresh(invite)
        return invite

    async def pending_invites(self, inviter: User) -> list[FriendInvite]:
        result = await self.db.execute(
            select(FriendInvite)
            .where(
                FriendInvite.inviter_id == inviter.id,
                FriendInvite.accepted_at.is_(None),
                FriendInvite.expires_at > datetime.now(UTC),
            )
            .order_by(FriendInvite.created_at.desc())
        )
        return list(result.scalars().all())

    async def cancel_invite(self, inviter: User, invite_id: UUID) -> bool:
        result = await self.db.execute(
            delete(FriendInvite)
            .where(
                FriendInvite.id == invite_id,
                FriendInvite.inviter_id == inviter.id,
                FriendInvite.accepted_at.is_(None),
            )
            .returning(FriendInvite.id)
        )
        return result.scalar_one_or_none() is not None

    async def open_invite(self, token: str, *, for_update: bool = False) -> FriendInvite | None:
        """The unused, unexpired invite behind a link, whose inviter is still active."""
        query = (
            select(FriendInvite)
            .join(User, User.id == FriendInvite.inviter_id)
            .where(
                FriendInvite.token == token,
                FriendInvite.accepted_at.is_(None),
                FriendInvite.expires_at > datetime.now(UTC),
                User.is_active.is_(True),
            )
        )
        if for_update:
            query = query.with_for_update(of=FriendInvite)
        return (await self.db.execute(query)).scalar_one_or_none()

    async def accept(self, invite: FriendInvite, user: User) -> User:
        """Make the inviter and the user friends and use up the link. Returns the inviter."""
        if invite.inviter_id == user.id:
            raise CannotFriendYourselfError
        first, second = ordered_pair(invite.inviter_id, user.id)
        # Already being friends is fine: the link is still used up and the friendship stays.
        await self.db.execute(
            insert(Friendship)
            .values(user_a_id=first, user_b_id=second)
            .on_conflict_do_nothing(constraint="uq_friendships_pair")
        )
        invite.accepted_at = datetime.now(UTC)
        invite.accepted_by = user.id
        await self.db.flush()
        # open_invite only hands out invites whose inviter exists, and the row is locked.
        return await self.db.get_one(User, invite.inviter_id)
