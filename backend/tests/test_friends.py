"""Friends: invite links, accepting them, the friend list and ending a friendship."""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.friend import FriendInvite, Friendship
from tests.friend_helpers import befriend, make_user


async def friendship_count(db_session: AsyncSession, user) -> int:
    """Friendships the user is in; other tests' rows share the database."""
    return (
        await db_session.execute(
            select(func.count())
            .select_from(Friendship)
            .where(or_(Friendship.user_a_id == user.id, Friendship.user_b_id == user.id))
        )
    ).scalar_one()


class TestFriendInvites:
    @pytest.mark.asyncio
    async def test_accepting_a_link_makes_both_sides_friends(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        ana, ana_headers = await make_user(db_session, "Ana")
        invite = (await client.post("/api/v1/friends/invites", headers=auth_headers)).json()

        preview = await client.post(
            "/api/v1/friends/invites/preview", json={"token": invite["token"]}, headers=ana_headers
        )
        assert preview.status_code == 200
        assert preview.json()["inviter"]["display_name"] == "Test User"
        assert preview.json()["already_friends"] is False
        assert preview.json()["own_invite"] is False

        accepted = await client.post(
            "/api/v1/friends/accept", json={"token": invite["token"]}, headers=ana_headers
        )
        assert accepted.status_code == 200
        assert accepted.json()["id"] == str(test_user.id)

        mine = (await client.get("/api/v1/friends", headers=auth_headers)).json()
        hers = (await client.get("/api/v1/friends", headers=ana_headers)).json()
        assert [f["id"] for f in mine] == [str(ana.id)]
        assert [f["id"] for f in hers] == [str(test_user.id)]
        assert mine[0]["since"]
        # A used link is no longer pending.
        assert (await client.get("/api/v1/friends/invites", headers=auth_headers)).json() == []

    @pytest.mark.asyncio
    async def test_a_link_works_once(
        self, client: AsyncClient, db_session: AsyncSession, auth_headers
    ):
        _, ana_headers = await make_user(db_session, "Ana")
        _, bea_headers = await make_user(db_session, "Bea")
        token = (await client.post("/api/v1/friends/invites", headers=auth_headers)).json()["token"]

        first = await client.post(
            "/api/v1/friends/accept", json={"token": token}, headers=ana_headers
        )
        second = await client.post(
            "/api/v1/friends/accept", json={"token": token}, headers=bea_headers
        )

        assert first.status_code == 200
        assert second.status_code == 404
        assert second.json()["error_code"] == "FRIEND_INVITE_INVALID"
        assert (await client.get("/api/v1/friends", headers=bea_headers)).json() == []

    @pytest.mark.asyncio
    async def test_an_expired_link_is_refused(
        self, client: AsyncClient, db_session: AsyncSession, auth_headers
    ):
        _, ana_headers = await make_user(db_session, "Ana")
        invite = (await client.post("/api/v1/friends/invites", headers=auth_headers)).json()
        row = await db_session.get(FriendInvite, invite["id"])
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await db_session.commit()

        response = await client.post(
            "/api/v1/friends/accept", json={"token": invite["token"]}, headers=ana_headers
        )

        assert response.status_code == 404
        assert response.json()["error_code"] == "FRIEND_INVITE_INVALID"

    @pytest.mark.asyncio
    async def test_your_own_link_cannot_make_you_your_friend(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        token = (await client.post("/api/v1/friends/invites", headers=auth_headers)).json()["token"]

        preview = await client.post(
            "/api/v1/friends/invites/preview", json={"token": token}, headers=auth_headers
        )
        response = await client.post(
            "/api/v1/friends/accept", json={"token": token}, headers=auth_headers
        )

        assert preview.json()["own_invite"] is True
        assert response.status_code == 400
        assert response.json()["error_code"] == "CANNOT_FRIEND_YOURSELF"
        assert await friendship_count(db_session, test_user) == 0
        # The link is still there to send to someone else.
        assert len((await client.get("/api/v1/friends/invites", headers=auth_headers)).json()) == 1

    @pytest.mark.asyncio
    async def test_accepting_a_second_link_from_a_friend_keeps_one_friendship(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        _, ana_headers = await make_user(db_session, "Ana")
        await befriend(client, auth_headers, ana_headers)
        await befriend(client, ana_headers, auth_headers)

        assert await friendship_count(db_session, test_user) == 1

    @pytest.mark.asyncio
    async def test_only_the_inviter_can_cancel_a_link(
        self, client: AsyncClient, db_session: AsyncSession, auth_headers
    ):
        _, ana_headers = await make_user(db_session, "Ana")
        invite = (await client.post("/api/v1/friends/invites", headers=auth_headers)).json()

        theirs = await client.delete(f"/api/v1/friends/invites/{invite['id']}", headers=ana_headers)
        mine = await client.delete(f"/api/v1/friends/invites/{invite['id']}", headers=auth_headers)
        accepted = await client.post(
            "/api/v1/friends/accept", json={"token": invite["token"]}, headers=ana_headers
        )

        assert theirs.status_code == 404
        assert mine.status_code == 204
        assert accepted.status_code == 404

    @pytest.mark.asyncio
    async def test_a_deactivated_inviters_link_is_dead(
        self, client: AsyncClient, db_session: AsyncSession, auth_headers
    ):
        ana, ana_headers = await make_user(db_session, "Ana")
        token = (await client.post("/api/v1/friends/invites", headers=ana_headers)).json()["token"]
        ana.is_active = False
        await db_session.commit()

        response = await client.post(
            "/api/v1/friends/accept", json={"token": token}, headers=auth_headers
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_creating_links_is_rate_limited(self, client: AsyncClient, auth_headers):
        codes = [
            (await client.post("/api/v1/friends/invites", headers=auth_headers)).status_code
            for _ in range(21)
        ]

        assert codes[:20] == [201] * 20
        assert codes[20] == 429


class TestRemoveFriend:
    @pytest.mark.asyncio
    async def test_either_side_can_end_it(
        self, client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
    ):
        ana, ana_headers = await make_user(db_session, "Ana")
        await befriend(client, auth_headers, ana_headers)

        response = await client.delete(f"/api/v1/friends/{test_user.id}", headers=ana_headers)

        assert response.status_code == 204
        assert (await client.get("/api/v1/friends", headers=auth_headers)).json() == []
        again = await client.delete(f"/api/v1/friends/{ana.id}", headers=auth_headers)
        assert again.status_code == 404
        assert again.json()["error_code"] == "FRIEND_NOT_FOUND"

    @pytest.mark.asyncio
    async def test_deactivated_friends_are_not_listed(
        self, client: AsyncClient, db_session: AsyncSession, auth_headers
    ):
        ana, ana_headers = await make_user(db_session, "Ana")
        await befriend(client, auth_headers, ana_headers)
        ana.is_active = False
        await db_session.commit()

        assert (await client.get("/api/v1/friends", headers=auth_headers)).json() == []

    @pytest.mark.asyncio
    async def test_requires_auth(self, client: AsyncClient):
        assert (await client.get("/api/v1/friends")).status_code in (401, 403)
        assert (await client.post("/api/v1/friends/invites")).status_code in (401, 403)
