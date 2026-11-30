"""Ingestion queues. The API depends on the `IngestionQueue` protocol only."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol
from uuid import UUID


class IngestionQueue(Protocol):
    async def enqueue(self, document_id: UUID) -> None: ...


class InlineIngestionQueue:
    """Runs ingestion in the same process, awaiting it before returning. Used by tests and
    by single-process deployments; production uses the Celery queue."""

    def __init__(self, runner: Callable[[UUID], Awaitable[None]]) -> None:
        self.runner = runner

    async def enqueue(self, document_id: UUID) -> None:
        await self.runner(document_id)


class CeleryIngestionQueue:
    """Publishes the document id to Redis; a worker process picks it up."""

    async def enqueue(self, document_id: UUID) -> None:
        from app.workers.tasks import ingest_document

        await asyncio.to_thread(ingest_document.delay, str(document_id))
