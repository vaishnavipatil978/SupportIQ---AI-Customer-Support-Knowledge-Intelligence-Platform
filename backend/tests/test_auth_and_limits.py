from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from fakeredis import FakeAsyncRedis

from app.core.exceptions import RateLimitedError, UnauthorizedError
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    verify_password,
)
from app.services.rate_limiter import FixedWindowRateLimiter

SECRET = "x" * 40


def test_password_hash_is_salted_and_verifiable() -> None:
    first = hash_password("correct horse battery")
    second = hash_password("correct horse battery")

    assert first != second
    assert first.startswith("$argon2id$")
    assert verify_password("correct horse battery", first)
    assert not verify_password("wrong", first)


def test_verify_password_rejects_malformed_hash() -> None:
    assert verify_password("anything", "not-a-hash") is False


def test_access_token_round_trip() -> None:
    user_id = uuid4()
    token = create_access_token(user_id=user_id, role="ADMIN", secret=SECRET, ttl=timedelta(minutes=5))

    claims = decode_access_token(token, SECRET)

    assert claims["sub"] == str(user_id)
    assert claims["role"] == "ADMIN"
    assert claims["typ"] == "access"


def test_expired_token_is_rejected() -> None:
    past = datetime.now(UTC) - timedelta(hours=2)
    token = create_access_token(user_id=uuid4(), role="USER", secret=SECRET, ttl=timedelta(minutes=5), now=past)

    with pytest.raises(UnauthorizedError):
        decode_access_token(token, SECRET)


def test_token_signed_with_other_secret_is_rejected() -> None:
    token = create_access_token(user_id=uuid4(), role="USER", secret="y" * 40, ttl=timedelta(minutes=5))

    with pytest.raises(UnauthorizedError):
        decode_access_token(token, SECRET)


def test_unsigned_alg_none_token_is_rejected() -> None:
    forged = jwt.encode({"sub": str(uuid4()), "typ": "access", "iat": 0,
                         "exp": 9999999999, "iss": "supportiq"}, key="", algorithm="none")

    with pytest.raises(UnauthorizedError):
        decode_access_token(forged, SECRET)


def test_refresh_token_cannot_be_used_as_access_token() -> None:
    claims_without_access_type = {
        "sub": str(uuid4()),
        "role": "USER",
        "typ": "refresh",
        "iss": "supportiq",
        "iat": datetime.now(UTC),
        "exp": datetime.now(UTC) + timedelta(minutes=5),
    }
    token = jwt.encode(claims_without_access_type, SECRET, algorithm="HS256")

    with pytest.raises(UnauthorizedError):
        decode_access_token(token, SECRET)


def test_refresh_tokens_are_random_and_hashed_for_storage() -> None:
    token = new_refresh_token()

    assert token != new_refresh_token()
    assert len(token) >= 60
    digest = hash_refresh_token(token)
    assert digest != token
    assert len(digest) == 64
    assert hash_refresh_token(token) == digest


async def test_rate_limiter_blocks_after_limit_and_reports_retry_after() -> None:
    limiter = FixedWindowRateLimiter(FakeAsyncRedis(), window_seconds=60)

    decisions = [await limiter.hit("203.0.113.7", limit=3) for _ in range(4)]

    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert decisions[0].remaining == 2
    assert decisions[-1].retry_after > 0


async def test_enforce_raises_rate_limited_error_with_429_semantics() -> None:
    limiter = FixedWindowRateLimiter(FakeAsyncRedis(), window_seconds=60)
    await limiter.enforce("user-1", limit=1)

    with pytest.raises(RateLimitedError) as info:
        await limiter.enforce("user-1", limit=1)

    assert info.value.status_code == 429
    assert info.value.code == "RATE_LIMITED"


async def test_subjects_have_independent_counters() -> None:
    limiter = FixedWindowRateLimiter(FakeAsyncRedis(), window_seconds=60)
    await limiter.enforce("alice", limit=1)

    decision = await limiter.hit("bob", limit=1)

    assert decision.allowed


async def test_window_expiry_is_set_once_on_first_hit() -> None:
    redis = FakeAsyncRedis()
    limiter = FixedWindowRateLimiter(redis, window_seconds=60)

    await limiter.hit("carol", limit=100)
    await limiter.hit("carol", limit=100)
    ttl = await redis.ttl("ratelimit:carol")

    assert 0 < ttl <= 60
