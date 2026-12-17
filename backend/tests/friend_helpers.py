from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import create_access_token
from app.models.user import User
from tests.identity_helpers import add_users_with_identities


async def make_user(db_session: AsyncSession, name: str, **fields) -> tuple[User, dict[str, str]]:
    """Another signed-in user and the headers that authenticate as them."""
    unique = uuid4()
    user = User(
        id=unique,
        external_id=f"user-{unique}",
        email=f"{unique}@example.com",
        display_name=name,
        timezone="UTC",
        is_active=True,
        onboarding_completed=True,
        email_verified=True,
        **fields,
    )
    (identity,) = await add_users_with_identities(db_session, user)
    await db_session.commit()
    token = create_access_token(user.id, identity.id)
    return user, {"Authorization": f"Bearer {token}"}


async def befriend(client: AsyncClient, inviter_headers, invitee_headers) -> None:
    invite = await client.post("/api/v1/friends/invites", headers=inviter_headers)
    assert invite.status_code == 201, invite.text
    accepted = await client.post(
        "/api/v1/friends/accept", json={"token": invite.json()["token"]}, headers=invitee_headers
    )
    assert accepted.status_code == 200, accepted.text
