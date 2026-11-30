"""Authentication, authorisation and user management over real HTTP and PostgreSQL."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.enums import UserRole
from app.models.refresh_token import RefreshToken
from app.models.user import User
from tests.conftest import TEST_JWT_SECRET

pytestmark = pytest.mark.db

PASSWORD = "correct-horse-battery-staple"
ADMIN_PASSWORD = "admin-horse-battery-staple"


async def _register(client: httpx.AsyncClient, email: str = "alice@example.com", name: str = "Alice") -> dict:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": name, "password": PASSWORD},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _login(client: httpx.AsyncClient, email: str = "alice@example.com", password: str = PASSWORD) -> httpx.Response:
    return await client.post("/api/v1/auth/login", json={"email": email, "password": password})


async def _login_tokens(client: httpx.AsyncClient, email: str = "alice@example.com") -> dict:
    response = await _login(client, email)
    assert response.status_code == 200, response.text
    return response.json()


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _make_admin(db_app, client: httpx.AsyncClient, email: str = "admin@example.com") -> dict:
    """Create an admin the same way operators do: through the service, not the HTTP API."""
    from app.services.auth import AuthService

    async with db_app.state.session_factory() as session:
        await AuthService(session, db_app.state.settings).create_staff_account(
            email=email, full_name="Admin", password=ADMIN_PASSWORD, role=UserRole.ADMIN
        )
    response = await _login(client, email, ADMIN_PASSWORD)
    assert response.status_code == 200
    return response.json()


# --- registration ------------------------------------------------------------------


async def test_register_creates_customer_and_normalises_email(db_client: httpx.AsyncClient) -> None:
    body = await _register(db_client, email="  Alice@Example.COM ")

    assert body["email"] == "alice@example.com"
    assert body["role"] == "USER"
    assert body["is_active"] is True
    assert "password" not in body and "password_hash" not in body


async def test_duplicate_email_is_rejected_case_insensitively(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)

    response = await db_client.post(
        "/api/v1/auth/register",
        json={"email": "ALICE@example.com", "full_name": "Other", "password": PASSWORD},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CONFLICT"


async def test_weak_password_is_rejected_with_validation_envelope(db_client: httpx.AsyncClient) -> None:
    response = await db_client.post(
        "/api/v1/auth/register",
        json={"email": "bob@example.com", "full_name": "Bob", "password": "short"},
    )

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert any(d["field"] == "password" for d in body["error"]["details"])


async def test_password_is_stored_as_argon2_hash(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    await _register(db_client)

    stored = (await db_session.execute(select(User.password_hash))).scalar_one()

    assert stored.startswith("$argon2id$")
    assert PASSWORD not in stored


# --- login -----------------------------------------------------------------------


async def test_login_returns_tokens_and_profile_is_readable(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)
    tokens = await _login_tokens(db_client)

    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == 15 * 60
    profile = await db_client.get("/api/v1/users/me", headers=_bearer(tokens["access_token"]))
    assert profile.status_code == 200
    assert profile.json()["email"] == "alice@example.com"


async def test_wrong_password_and_unknown_email_return_identical_errors(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)

    wrong = await _login(db_client, password="not-the-password-at-all")
    unknown = await _login(db_client, email="nobody@example.com")

    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]


async def test_account_locks_after_repeated_failures(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)

    for _ in range(5):
        assert (await _login(db_client, password="wrong-password-value")).status_code == 401

    # Even the correct password is refused while the account is locked.
    assert (await _login(db_client)).status_code == 401


async def test_account_unlocks_after_lock_expires(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    await _register(db_client)
    for _ in range(5):
        await _login(db_client, password="wrong-password-value")

    await db_session.execute(update(User).values(locked_until=datetime.now(UTC) - timedelta(seconds=1)))
    await db_session.commit()

    assert (await _login(db_client)).status_code == 200


async def test_successful_login_clears_failure_counter(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    await _register(db_client)
    for _ in range(3):
        await _login(db_client, password="wrong-password-value")

    await _login_tokens(db_client)
    await db_session.refresh((await db_session.execute(select(User))).scalar_one())
    user = (await db_session.execute(select(User))).scalar_one()

    assert user.failed_login_count == 0
    assert user.last_login_at is not None


async def test_inactive_account_cannot_log_in(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    await _register(db_client)
    await db_session.execute(update(User).values(is_active=False))
    await db_session.commit()

    assert (await _login(db_client)).status_code == 401


# --- tokens ----------------------------------------------------------------------


async def test_missing_or_malformed_authorization_is_rejected(db_client: httpx.AsyncClient) -> None:
    assert (await db_client.get("/api/v1/users/me")).status_code == 401
    assert (await db_client.get("/api/v1/users/me", headers={"Authorization": "Token abc"})).status_code == 401


async def test_forged_token_is_rejected(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)
    forged = create_access_token(user_id=uuid4(), role="ADMIN", secret="z" * 40,
                                 ttl=timedelta(minutes=5))

    response = await db_client.get("/api/v1/users/me", headers=_bearer(forged))

    assert response.status_code == 401


async def test_expired_token_is_rejected(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)
    tokens = await _login_tokens(db_client)
    expired = create_access_token(
        user_id=uuid4(), role="USER", secret=TEST_JWT_SECRET,
        ttl=timedelta(minutes=1), now=datetime.now(UTC) - timedelta(hours=1),
    )

    assert (await db_client.get("/api/v1/users/me", headers=_bearer(expired))).status_code == 401
    assert (await db_client.get("/api/v1/users/me", headers=_bearer(tokens["access_token"]))).status_code == 200


async def test_refresh_token_cannot_authenticate_api_calls(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)
    tokens = await _login_tokens(db_client)

    response = await db_client.get("/api/v1/users/me", headers=_bearer(tokens["refresh_token"]))

    assert response.status_code == 401


async def test_token_for_deleted_or_unknown_user_is_rejected(db_client: httpx.AsyncClient) -> None:
    ghost = create_access_token(user_id=uuid4(), role="USER", secret=TEST_JWT_SECRET, ttl=timedelta(minutes=5))

    assert (await db_client.get("/api/v1/users/me", headers=_bearer(ghost))).status_code == 401


# --- refresh rotation & reuse detection ------------------------------------------


async def test_refresh_rotates_and_old_token_stops_working(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)
    first = await _login_tokens(db_client)

    rotated = await db_client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert rotated.status_code == 200
    second = rotated.json()
    assert second["refresh_token"] != first["refresh_token"]

    replay = await db_client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert replay.status_code == 401


async def test_reusing_rotated_token_revokes_the_whole_family(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)
    first = await _login_tokens(db_client)
    second = (await db_client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})).json()

    # An attacker replays the old token; the legitimate newest token must also die.
    await db_client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    legitimate = await db_client.post("/api/v1/auth/refresh", json={"refresh_token": second["refresh_token"]})

    assert legitimate.status_code == 401


async def test_reuse_detection_is_audited(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    await _register(db_client)
    first = await _login_tokens(db_client)
    await db_client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    await db_client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})

    actions = set((await db_session.execute(select(AuditLog.action))).scalars().all())

    assert "auth.refresh_reuse_detected" in actions


async def test_expired_refresh_token_is_rejected(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    await _register(db_client)
    tokens = await _login_tokens(db_client)
    await db_session.execute(update(RefreshToken).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
    await db_session.commit()

    response = await db_client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})

    assert response.status_code == 401


async def test_refresh_tokens_are_stored_only_as_hashes(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    await _register(db_client)
    tokens = await _login_tokens(db_client)

    stored = (await db_session.execute(select(RefreshToken.token_hash))).scalars().all()

    assert tokens["refresh_token"] not in stored
    assert all(len(h) == 64 for h in stored)


# --- logout -----------------------------------------------------------------------


async def test_logout_revokes_session_and_is_idempotent(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)
    tokens = await _login_tokens(db_client)

    first = await db_client.post("/api/v1/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    again = await db_client.post("/api/v1/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    refresh = await db_client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})

    assert first.status_code == again.status_code == 204
    assert refresh.status_code == 401


async def test_logout_with_unknown_token_does_not_reveal_validity(db_client: httpx.AsyncClient) -> None:
    response = await db_client.post("/api/v1/auth/logout", json={"refresh_token": "x" * 40})

    assert response.status_code == 204


# --- authorisation & administration -----------------------------------------------


async def test_customer_cannot_list_users(db_client: httpx.AsyncClient) -> None:
    await _register(db_client)
    tokens = await _login_tokens(db_client)

    response = await db_client.get("/api/v1/users", headers=_bearer(tokens["access_token"]))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_admin_lists_users_with_pagination(db_client: httpx.AsyncClient, db_app) -> None:
    await _register(db_client, "a@example.com", "A")
    await _register(db_client, "b@example.com", "B")
    admin = await _make_admin(db_app, db_client)

    response = await db_client.get("/api/v1/users?limit=1&offset=0", headers=_bearer(admin["access_token"]))

    body = response.json()
    assert response.status_code == 200
    assert body["total"] == 3
    assert len(body["items"]) == 1


async def test_pagination_bounds_are_enforced(db_client: httpx.AsyncClient, db_app) -> None:
    admin = await _make_admin(db_app, db_client)

    response = await db_client.get("/api/v1/users?limit=0", headers=_bearer(admin["access_token"]))

    assert response.status_code == 422


async def test_admin_changes_role_and_change_is_audited(db_client: httpx.AsyncClient, db_app, db_session: AsyncSession) -> None:
    await _register(db_client)
    admin = await _make_admin(db_app, db_client)
    target = (await db_session.execute(select(User).where(User.email == "alice@example.com"))).scalar_one()

    response = await db_client.patch(
        f"/api/v1/users/{target.id}/role",
        json={"role": "SUPPORT_AGENT"},
        headers=_bearer(admin["access_token"]),
    )

    assert response.status_code == 200
    assert response.json()["role"] == "SUPPORT_AGENT"
    entry = (await db_session.execute(select(AuditLog).where(AuditLog.action == "user.role_changed"))).scalar_one()
    assert entry.details == {"from": "USER", "to": "SUPPORT_AGENT"}


async def test_admin_cannot_change_own_role(db_client: httpx.AsyncClient, db_app, db_session: AsyncSession) -> None:
    admin = await _make_admin(db_app, db_client)
    me = (await db_client.get("/api/v1/users/me", headers=_bearer(admin["access_token"]))).json()

    response = await db_client.patch(
        f"/api/v1/users/{me['id']}/role", json={"role": "USER"}, headers=_bearer(admin["access_token"])
    )

    assert response.status_code == 403


async def test_customer_cannot_change_roles(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    await _register(db_client)
    tokens = await _login_tokens(db_client)
    target_id = (await db_session.execute(select(User.id))).scalar_one()

    response = await db_client.patch(
        f"/api/v1/users/{target_id}/role", json={"role": "ADMIN"}, headers=_bearer(tokens["access_token"])
    )

    assert response.status_code == 403


async def test_deactivation_ends_sessions_and_blocks_login(db_client: httpx.AsyncClient, db_app, db_session: AsyncSession) -> None:
    await _register(db_client)
    customer = await _login_tokens(db_client)
    admin = await _make_admin(db_app, db_client)
    target_id = (await db_session.execute(select(User.id).where(User.email == "alice@example.com"))).scalar_one()

    response = await db_client.patch(
        f"/api/v1/users/{target_id}/active", json={"is_active": False}, headers=_bearer(admin["access_token"])
    )

    assert response.status_code == 200
    assert (await db_client.get("/api/v1/users/me", headers=_bearer(customer["access_token"]))).status_code == 401
    assert (await db_client.post("/api/v1/auth/refresh", json={"refresh_token": customer["refresh_token"]})).status_code == 401
    assert (await _login(db_client)).status_code == 401


async def test_admin_cannot_deactivate_self(db_client: httpx.AsyncClient, db_app) -> None:
    admin = await _make_admin(db_app, db_client)
    me = (await db_client.get("/api/v1/users/me", headers=_bearer(admin["access_token"]))).json()

    response = await db_client.patch(
        f"/api/v1/users/{me['id']}/active", json={"is_active": False}, headers=_bearer(admin["access_token"])
    )

    assert response.status_code == 403


async def test_unknown_user_id_returns_not_found(db_client: httpx.AsyncClient, db_app) -> None:
    admin = await _make_admin(db_app, db_client)

    response = await db_client.patch(
        f"/api/v1/users/{uuid4()}/role", json={"role": "USER"}, headers=_bearer(admin["access_token"])
    )

    assert response.status_code == 404


async def test_malformed_user_id_is_a_validation_error(db_client: httpx.AsyncClient, db_app) -> None:
    admin = await _make_admin(db_app, db_client)

    response = await db_client.patch(
        "/api/v1/users/not-a-uuid/role", json={"role": "USER"}, headers=_bearer(admin["access_token"])
    )

    assert response.status_code == 422


async def test_login_writes_audit_trail(db_client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    await _register(db_client)
    await _login(db_client, password="wrong-password-value")
    await _login_tokens(db_client)

    actions = (await db_session.execute(select(AuditLog.action))).scalars().all()

    assert "auth.registered" in actions
    assert "auth.login_failed" in actions
    assert "auth.login_succeeded" in actions


async def test_staff_creation_refuses_customer_role_and_duplicates(db_app, db_session: AsyncSession) -> None:
    from app.core.exceptions import ConflictError
    from app.services.auth import AuthService

    service = AuthService(db_session, db_app.state.settings)
    with pytest.raises(ValueError):
        await service.create_staff_account(email="x@example.com", full_name="X", password=PASSWORD, role=UserRole.USER)

    await service.create_staff_account(email="ops@example.com", full_name="Ops", password=PASSWORD,
                                       role=UserRole.SUPPORT_AGENT)
    with pytest.raises(ConflictError):
        await service.create_staff_account(email="OPS@example.com", full_name="Ops", password=PASSWORD,
                                           role=UserRole.SUPPORT_AGENT)
