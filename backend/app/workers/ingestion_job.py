"""The ingestion job: builds its own resources (the worker is a separate process) and
runs the IngestionService for one document."""

from uuid import UUID

import httpx

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import create_engine, create_session_factory
from app.services.bootstrap import build_embedding_service, validate_schema_settings
from app.services.ingestion import IngestionService
from app.services.storage import FileStorage


async def run_ingestion(document_id: UUID, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    validate_schema_settings(settings)
    configure_logging(level=settings.log_level, json_output=settings.log_json)
    engine = create_engine(settings.database_url)
    factory = create_session_factory(engine)
    try:
        async with httpx.AsyncClient() as http, factory() as session:
            embeddings = build_embedding_service(settings, http)
            if embeddings is None:
                raise RuntimeError("EMBEDDING_API_KEY is not configured; cannot ingest documents")
            service = IngestionService(
                session,
                FileStorage(settings.upload_dir),
                embeddings,
                http,
                chunk_max_chars=settings.chunk_max_chars,
                chunk_overlap_chars=settings.chunk_overlap_chars,
            )
            await service.run(document_id)
    finally:
        await engine.dispose()
