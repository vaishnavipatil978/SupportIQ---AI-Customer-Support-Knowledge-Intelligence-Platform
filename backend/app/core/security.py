"""Password hashing and token primitives. Framework-free and unit-testable."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.exceptions import UnauthorizedError

_hasher = PasswordHasher()  # Argon2id with library defaults (memory-hard)

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "supportiq"


class TokenType(StrEnum):
    ACCESS = "access"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def create_access_token(
    *,
    user_id: UUID,
    role: str,
    secret: str,
    ttl: timedelta,
    now: datetime | None = None,
) -> str:
    issued_at = now or datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": str(user_id),
        "role": role,
        "typ": TokenType.ACCESS.value,
        "iss": JWT_ISSUER,
        "iat": issued_at,
        "exp": issued_at + ttl,
        "jti": secrets.token_hex(16),
    }
    return jwt.encode(claims, secret, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str, secret: str) -> dict[str, Any]:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            secret,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            options={"require": ["exp", "iat", "sub", "typ"]},
        )
    except jwt.PyJWTError as exc:
        raise UnauthorizedError("Invalid or expired token") from exc
    if claims.get("typ") != TokenType.ACCESS.value:
        raise UnauthorizedError("Invalid token type")
    return claims


def new_refresh_token() -> str:
    """Opaque, high-entropy refresh token. Only its hash is persisted."""
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
