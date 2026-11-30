"""Celery task definitions. Each task is a thin wrapper around an async job."""

import asyncio
import logging
from uuid import UUID

from app.workers.celery_app import celery_app
from app.workers.ingestion_job import run_ingestion

logger = logging.getLogger("app.worker")


@celery_app.task(name="supportiq.ingest_document", bind=True, max_retries=0)
def ingest_document(self, document_id: str) -> None:
    logger.info("ingestion task started", extra={"fields": {"document_id": document_id}})
    asyncio.run(run_ingestion(UUID(document_id)))
