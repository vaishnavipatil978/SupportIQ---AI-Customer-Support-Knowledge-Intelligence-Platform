"""Redis-backed fixed-window rate limiter.

INCR is atomic, so concurrent requests cannot both pass the check. The expiry is set
only when the window's first request arrives, so the window cannot be extended
indefinitely by continued traffic."""

from dataclasses import dataclass
from typing import Protocol

from app.core.exceptions import RateLimitedError


class CounterStore(Protocol):
    async def incr(self, key: str) -> int: ...

    async def expire(self, key: str, seconds: int) -> bool | int: ...

    async def ttl(self, key: str) -> int: ...


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int


class FixedWindowRateLimiter:
    def __init__(self, store: CounterStore, *, window_seconds: int = 60, prefix: str = "ratelimit") -> None:
        self.store = store
        self.window_seconds = window_seconds
        self.prefix = prefix

    async def hit(self, subject: str, limit: int) -> RateLimitDecision:
        key = f"{self.prefix}:{subject}"
        count = await self.store.incr(key)
        if count == 1:
            await self.store.expire(key, self.window_seconds)
        ttl = await self.store.ttl(key)
        retry_after = max(ttl, 1)
        allowed = count <= limit
        return RateLimitDecision(
            allowed=allowed,
            limit=limit,
            remaining=max(limit - count, 0),
            retry_after=0 if allowed else retry_after,
        )

    async def enforce(self, subject: str, limit: int) -> RateLimitDecision:
        decision = await self.hit(subject, limit)
        if not decision.allowed:
            raise RateLimitedError(details=[{"field": "retry_after", "message": str(decision.retry_after)}])
        return decision
