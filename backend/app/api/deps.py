"""Request dependencies: database session, authenticated user, role enforcement, runtime
services and rate limits."""

from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Header, Request
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import (
    ForbiddenError,
    RateLimitedError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from app.core.logging import user_id_var
from app.core.security import decode_access_token
from app.llm.base import LLMProvider
from app.models.enums import UserRole
from app.models.user import User
from app.repositories.users import UserRepository
from app.services.queue import IngestionQueue
from app.services.rate_limiter import FixedWindowRateLimiter
from app.services.runtime import RagRuntime
from app.services.storage import FileStorage


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory = request.app.state.session_factory
    async with factory() as session:
        yield session


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_storage(request: Request) -> FileStorage:
    storage: FileStorage = request.app.state.storage
    return storage


def get_queue(request: Request) -> IngestionQueue:
    queue: IngestionQueue = request.app.state.queue
    return queue


def get_rag_runtime(request: Request) -> RagRuntime:
    runtime: RagRuntime | None = request.app.state.rag
    if runtime is None:
        raise ServiceUnavailableError(
            "The AI assistant is not configured on this server",
            code="AI_NOT_CONFIGURED",
        )
    return runtime


DbSession = Annotated[AsyncSession, Depends(get_db_session)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]
Storage = Annotated[FileStorage, Depends(get_storage)]
Queue = Annotated[IngestionQueue, Depends(get_queue)]
Runtime = Annotated[RagRuntime, Depends(get_rag_runtime)]


def get_optional_llm(request: Request) -> LLMProvider | None:
    runtime: RagRuntime | None = request.app.state.rag
    return runtime.llm if runtime is not None else None


OptionalLLM = Annotated[LLMProvider | None, Depends(get_optional_llm)]


async def get_current_user(
    request: Request,
    session: DbSession,
    settings: AppSettings,
    authorization: Annotated[str | None, Header()] = None,
) -> User:
    if not authorization or not authorization.startswith("Bearer "):
        raise UnauthorizedError("Authentication is required")
    token = authorization[len("Bearer ") :].strip()
    claims = decode_access_token(token, settings.jwt_secret.get_secret_value())

    try:
        user_id = UUID(str(claims["sub"]))
    except ValueError as exc:
        raise UnauthorizedError("Invalid token subject") from exc

    user = await UserRepository(session).get_by_id(user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("Account is not available")

    # Makes the user visible to the access log and to every log line in this request.
    request.state.user_id = str(user.id)
    user_id_var.set(str(user.id))
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_roles(*roles: UserRole) -> Callable[..., Coroutine[Any, Any, User]]:
    allowed = frozenset(role.value for role in roles)

    async def dependency(user: CurrentUser) -> User:
        if user.role not in allowed:
            raise ForbiddenError()
        return user

    return dependency


def _limiter(request: Request) -> FixedWindowRateLimiter | None:
    redis = request.app.state.redis
    if redis is None:
        return None
    return FixedWindowRateLimiter(redis, window_seconds=60)


async def _enforce(limiter: FixedWindowRateLimiter | None, subject: str, limit: int) -> None:
    if limiter is None:
        return
    try:
        await limiter.enforce(subject, limit)
    except RedisError as exc:
        # Refuse rather than silently disable limits when the counter store is down.
        raise ServiceUnavailableError("Rate limiting is temporarily unavailable") from exc
    except RateLimitedError:
        raise


async def enforce_ip_limit(request: Request, settings: AppSettings) -> None:
    client = request.client.host if request.client else "unknown"
    await _enforce(_limiter(request), f"ip:{client}:{request.url.path}", settings.rate_limit_anonymous)


async def enforce_user_limit(request: Request, settings: AppSettings, user: CurrentUser) -> User:
    limit = settings.rate_limit_admin if user.role == UserRole.ADMIN.value else settings.rate_limit_user
    await _enforce(_limiter(request), f"user:{user.id}", limit)
    return user


UserRateLimited = Annotated[User, Depends(enforce_user_limit)]
