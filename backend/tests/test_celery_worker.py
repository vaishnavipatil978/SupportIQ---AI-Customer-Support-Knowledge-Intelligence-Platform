"""Celery wiring: the task is registered, the queue hands it the document id, and the task runs
the ingestion job. Uses Celery's synchronous `apply` and a stubbed job, so no broker is needed."""

import uuid

import pytest

from app.services import queue as queue_module
from app.workers import tasks
from app.workers.celery_app import celery_app


def test_task_is_registered_with_the_expected_name() -> None:
    assert "supportiq.ingest_document" in celery_app.tasks


def test_worker_is_configured_for_safe_delivery() -> None:
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert celery_app.conf.task_serializer == "json"
    assert "json" in celery_app.conf.accept_content


def test_task_runs_ingestion_for_the_given_document(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[uuid.UUID] = []

    async def fake_run(document_id: uuid.UUID, settings=None) -> None:  # type: ignore[no-untyped-def]
        received.append(document_id)

    monkeypatch.setattr(tasks, "run_ingestion", fake_run)
    document_id = uuid.uuid4()

    result = tasks.ingest_document.apply(args=[str(document_id)])

    assert result.successful()
    assert received == [document_id]


async def test_queue_publishes_the_document_id(monkeypatch: pytest.MonkeyPatch) -> None:
    published: list[str] = []
    monkeypatch.setattr(tasks.ingest_document, "delay", lambda document_id: published.append(document_id))
    document_id = uuid.uuid4()

    await queue_module.CeleryIngestionQueue().enqueue(document_id)

    assert published == [str(document_id)]
