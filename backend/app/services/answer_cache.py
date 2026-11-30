"""Answer cache in Redis.

The key contains the knowledge-base version, the normalised question, the model and the
prompt version. Any document change bumps the knowledge-base version, which changes every
key, so a stale answer is unreachable rather than merely expired. Only answers that are
safe to reuse are cached: high confidence, grounded, complete, and asked without history.
"""

import hashlib
import json
import logging
from typing import Any, Protocol
from uuid import UUID

from redis.exceptions import RedisError

from app.rag.prompts import SYSTEM_PROMPT_VERSION

logger = logging.getLogger("app.cache")


class KeyValueStore(Protocol):
    async def get(self, key: str) -> bytes | str | None: ...

    async def set(self, key: str, value: str, ex: int | None = None) -> Any: ...


def normalise_question(question: str) -> str:
    return " ".join(question.lower().split())


class AnswerCache:
    def __init__(self, store: KeyValueStore, *, ttl_seconds: int, model: str) -> None:
        self.store = store
        self.ttl_seconds = ttl_seconds
        self.model = model

    def key(self, knowledge_base_id: UUID, kb_version: int, question: str) -> str:
        material = "|".join(
            [str(knowledge_base_id), str(kb_version), normalise_question(question), self.model,
             SYSTEM_PROMPT_VERSION]
        )
        return "answer:" + hashlib.sha256(material.encode("utf-8")).hexdigest()

    async def get(self, key: str) -> dict[str, Any] | None:
        try:
            raw = await self.store.get(key)
        except RedisError:
            # A cache outage must not stop answers: fall through to generation.
            logger.warning("answer cache unavailable; generating without cache", exc_info=True)
            return None
        if raw is None:
            return None
        try:
            payload: dict[str, Any] = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning("discarding corrupt cache entry", extra={"fields": {"key": key}})
            return None
        return payload

    async def put(self, key: str, payload: dict[str, Any]) -> None:
        try:
            await self.store.set(key, json.dumps(payload, default=str), ex=self.ttl_seconds)
        except RedisError:
            logger.warning("answer cache write failed", exc_info=True)
