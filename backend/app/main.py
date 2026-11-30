"""Application factory.

Run with:  uvicorn app.main:create_app --factory
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from app.api import health
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import create_engine, create_session_factory
from app.middleware.error_handlers import register_exception_handlers
from app.middleware.request_context import RequestContextMiddleware
from app.services.bootstrap import build_rag_runtime, validate_schema_settings
from app.services.queue import CeleryIngestionQueue, InlineIngestionQueue
from app.services.storage import FileStorage


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await app.state.http.aclose()
        if app.state.redis is not None:
            await app.state.redis.aclose()
        await app.state.engine.dispose()


def _inline_runner(app: FastAPI) -> Callable[[UUID], Awaitable[None]]:
    """Run ingestion in-process with its own session, using the app's shared resources."""

    async def run(document_id: UUID) -> None:
        from app.workers.ingestion_job import run_ingestion

        await run_ingestion(document_id, settings=app.state.settings)

    return run


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(level=settings.log_level, json_output=settings.log_json)

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        summary="AI customer support and knowledge intelligence platform",
        lifespan=lifespan,
    )
    validate_schema_settings(settings)
    app.state.settings = settings
    # The engine and Redis client are lazy: no connection is opened until first use.
    app.state.engine = create_engine(settings.database_url)
    app.state.session_factory = create_session_factory(app.state.engine)
    app.state.redis = Redis.from_url(settings.redis_url)
    app.state.http = httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
    app.state.storage = FileStorage(settings.upload_dir)
    app.state.rag = build_rag_runtime(settings, app.state.http, app.state.redis)
    app.state.queue = (
        InlineIngestionQueue(_inline_runner(app))
        if settings.ingestion_queue_mode == "inline"
        else CeleryIngestionQueue()
    )

    register_exception_handlers(app)

    # Middleware order: the last one added is the outermost. CORS must see responses
    # from every layer, so it is added last.
    app.add_middleware(RequestContextMiddleware, header_name=settings.request_id_header)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", settings.request_id_header],
        expose_headers=[settings.request_id_header],
    )

    app.include_router(health.router)
    app.include_router(api_router)
    return app
