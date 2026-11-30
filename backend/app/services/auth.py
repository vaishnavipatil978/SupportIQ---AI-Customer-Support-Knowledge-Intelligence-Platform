"""Authentication use cases: register, login, refresh with rotation, logout.

Design points:
  * Login failures return the same error whether the email is unknown, the password is
    wrong, the account is locked, or the account is inactive (no account enumeration).
  * Password checks run for unknown emails too, so response time does not reveal
    which emails exist.
  * Argon2 hashing is CPU-heavy, so it runs in a worker thread, not on the event loop.
  * Refresh tokens rotate on every use. Presenting a token that was already rotated is
    treated as theft: the whole token family is revoked and the event is audited.
"""

import asyncio
import functools
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import ConflictError, UnauthorizedError
from app.core.security import (
    create_access_token,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    verify_password,
)
from app.models.enums import UserRole
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.audit import AuditRepository
from app.repositories.refresh_tokens import RefreshTokenRepository
from app.repositories.users import UserRepository

INVALID_CREDENTIALS = "Invalid email or password"


@functools.cache
def _timing_reference_hash() -> str:
    """A valid hash used to equalise timing when the email does not exist."""
    return hash_password("timing-reference-never-matches")


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int
    token_type: str = "bearer"


def normalise_email(email: str) -> str:
    return email.strip().lower()


class AuthService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.users = UserRepository(session)
        self.tokens = RefreshTokenRepository(session)
        self.audit = AuditRepository(session)

    # --- registration -----------------------------------------------------

    async def register(self, *, email: str, full_name: str, password: str, ip: str | None) -> User:
        normalised = normalise_email(email)
        if await self.users.get_by_email(normalised) is not None:
            raise ConflictError("An account with this email already exists")

        password_hash = await asyncio.to_thread(hash_password, password)
        user = User(
            email=normalised,
            full_name=full_name.strip(),
            password_hash=password_hash,
            role=UserRole.USER.value,
            is_active=True,
        )
        try:
            await self.users.add(user)
        except IntegrityError as exc:
            # Lost a race with a concurrent registration for the same email.
            await self.session.rollback()
            raise ConflictError("An account with this email already exists") from exc

        await self.audit.record("auth.registered", actor_id=user.id, target_type="user",
                                target_id=str(user.id), ip_address=ip)
        await self.session.commit()
        return user

    async def create_staff_account(
        self, *, email: str, full_name: str, password: str, role: UserRole
    ) -> User:
        """Operator-only path for creating ADMIN or SUPPORT_AGENT accounts (used by the CLI).
        It is deliberately not exposed over HTTP, so privilege cannot be self-granted."""
        if role is UserRole.USER:
            raise ValueError("Use register() for customer accounts")
        normalised = normalise_email(email)
        if await self.users.get_by_email(normalised) is not None:
            raise ConflictError("An account with this email already exists")
        password_hash = await asyncio.to_thread(hash_password, password)
        user = await self.users.add(
            User(email=normalised, full_name=full_name.strip(), password_hash=password_hash,
                 role=role.value, is_active=True)
        )
        await self.audit.record("auth.staff_account_created", actor_id=None, target_type="user",
                                target_id=str(user.id), details={"role": role.value})
        await self.session.commit()
        return user

    # --- login ------------------------------------------------------------

    async def login(self, *, email: str, password: str, ip: str | None) -> TokenPair:
        now = datetime.now(UTC)
        user = await self.users.get_by_email(normalise_email(email))

        if user is None:
            await asyncio.to_thread(verify_password, password, _timing_reference_hash())
            raise UnauthorizedError(INVALID_CREDENTIALS)

        if user.locked_until is not None and user.locked_until > now:
            await self.audit.record("auth.login_blocked_locked", actor_id=user.id, ip_address=ip)
            await self.session.commit()
            raise UnauthorizedError(INVALID_CREDENTIALS)

        password_ok = await asyncio.to_thread(verify_password, password, user.password_hash)
        if not password_ok:
            await self.users.record_failed_login(
                user,
                max_attempts=self.settings.auth_max_failed_logins,
                locked_until=now + timedelta(minutes=self.settings.auth_lockout_minutes),
            )
            await self.audit.record("auth.login_failed", actor_id=user.id, ip_address=ip)
            await self.session.commit()
            raise UnauthorizedError(INVALID_CREDENTIALS)

        if not user.is_active:
            raise UnauthorizedError(INVALID_CREDENTIALS)

        self.users.reset_login_failures(user)
        user.last_login_at = now
        pair = await self._issue_session(user, family_id=uuid4(), ip=ip, now=now)
        await self.audit.record("auth.login_succeeded", actor_id=user.id, ip_address=ip)
        await self.session.commit()
        return pair

    # --- refresh & logout -------------------------------------------------

    async def refresh(self, *, refresh_token: str, ip: str | None) -> TokenPair:
        now = datetime.now(UTC)
        stored = await self.tokens.get_by_hash(hash_refresh_token(refresh_token))
        if stored is None:
            raise UnauthorizedError("Invalid or expired refresh token")

        if stored.revoked_at is not None:
            # A rotated token was presented again: assume the token was stolen.
            await self.tokens.revoke_family(stored.family_id, now)
            await self.audit.record("auth.refresh_reuse_detected", actor_id=stored.user_id,
                                    details={"family_id": str(stored.family_id)}, ip_address=ip)
            await self.session.commit()
            raise UnauthorizedError("Invalid or expired refresh token")

        if _as_utc(stored.expires_at) <= now:
            raise UnauthorizedError("Invalid or expired refresh token")

        user = await self.users.get_by_id(stored.user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("Invalid or expired refresh token")

        pair = await self._issue_session(user, family_id=stored.family_id, ip=ip, now=now, rotated_from=stored)
        await self.session.commit()
        return pair

    async def logout(self, *, refresh_token: str, ip: str | None) -> None:
        """Always succeeds from the caller's point of view, so the endpoint does not reveal
        whether a token was valid."""
        stored = await self.tokens.get_by_hash(hash_refresh_token(refresh_token))
        if stored is not None:
            await self.tokens.revoke_family(stored.family_id, datetime.now(UTC))
            await self.audit.record("auth.logout", actor_id=stored.user_id, ip_address=ip)
        await self.session.commit()

    # --- helpers ----------------------------------------------------------

    async def _issue_session(
        self,
        user: User,
        *,
        family_id: UUID,
        ip: str | None,
        now: datetime,
        rotated_from: RefreshToken | None = None,
    ) -> TokenPair:
        raw_refresh = new_refresh_token()
        new_row = await self.tokens.add(
            RefreshToken(
                user_id=user.id,
                family_id=family_id,
                token_hash=hash_refresh_token(raw_refresh),
                expires_at=now + timedelta(days=self.settings.jwt_refresh_ttl_days),
                ip_address=ip,
            )
        )
        if rotated_from is not None:
            rotated_from.revoked_at = now
            rotated_from.replaced_by_id = new_row.id

        access_ttl = timedelta(minutes=self.settings.jwt_access_ttl_minutes)
        access = create_access_token(
            user_id=user.id,
            role=user.role,
            secret=self.settings.jwt_secret.get_secret_value(),
            ttl=access_ttl,
            now=now,
        )
        return TokenPair(
            access_token=access,
            refresh_token=raw_refresh,
            expires_in=int(access_ttl.total_seconds()),
        )


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
