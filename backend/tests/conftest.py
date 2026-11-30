import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import httpx
import pytest
from fakeredis import FakeAsyncRedis
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.main import create_app

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_JWT_SECRET = "test-secret-key-that-is-at-least-32-chars-long"
# Modules that read settings at import time (the Celery app) need a valid secret before
# any test module is imported.
os.environ.setdefault("JWT_SECRET", TEST_JWT_SECRET)

DATA_TABLES = (
    "citations",
    "llm_usage",
    "feedback",
    "messages",
    "support_tickets",
    "conversations",
    "document_chunks",
    "documents",
    "knowledge_bases",
    "audit_logs",
    "refresh_tokens",
    "users",
)

# Used when the server has no pgvector extension: the last revision that does not need it.
NO_VECTOR_REVISION = "0004_documents"


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "jwt_secret": TEST_JWT_SECRET,
        "app_env": "test",
        "log_json": True,
        "log_level": "WARNING",
        "cors_origins": ["http://localhost:5173"],
    }
    values.update(overrides)
    # _env_file=None keeps a developer's local .env from leaking into tests.
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    # raise_app_exceptions=False: we want to assert on the 500 response that the
    # client actually receives, not on the exception re-raised by the test transport.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


# --- database fixtures ------------------------------------------------------------
# Database tests need a real PostgreSQL. Set TEST_DATABASE_URL to a database whose
# name ends in "_test": the fixtures drop and recreate its schema before the run.


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set; database tests were skipped")
    name = make_url(url).database or ""
    if not name.endswith("_test"):
        raise RuntimeError("TEST_DATABASE_URL must point to a database whose name ends in '_test'")
    return url


def _asyncpg_dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


async def _reset_schema(url: str) -> None:
    conn = await asyncpg.connect(_asyncpg_dsn(url))
    try:
        await conn.execute("DROP SCHEMA public CASCADE")
        await conn.execute("CREATE SCHEMA public")
    finally:
        await conn.close()


def _alembic(url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "DATABASE_URL": url, "JWT_SECRET": TEST_JWT_SECRET}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture(scope="session")
def migrated_database(test_database_url: str) -> str:
    """Rebuild the schema with the real Alembic migrations, so tests run against exactly
    what production will run.

    Without the pgvector extension the head revision cannot be applied. The fixture then
    migrates to the last revision that does not need it, and tests that require pgvector
    are skipped with a clear reason (see `requires_vector`)."""
    asyncio.run(_reset_schema(test_database_url))
    result = _alembic(test_database_url, "upgrade", "head")
    if result.returncode == 0:
        return test_database_url
    if "vector" not in result.stderr:
        raise RuntimeError("alembic upgrade failed:\n" + result.stderr)

    asyncio.run(_reset_schema(test_database_url))
    fallback = _alembic(test_database_url, "upgrade", NO_VECTOR_REVISION)
    if fallback.returncode != 0:
        raise RuntimeError("alembic upgrade failed:\n" + fallback.stderr)
    return test_database_url


@pytest.fixture(scope="session")
def vector_available(migrated_database: str) -> bool:
    async def check() -> bool:
        conn = await asyncpg.connect(_asyncpg_dsn(migrated_database))
        try:
            return bool(await conn.fetchval("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
        finally:
            await conn.close()

    return asyncio.run(check())


@pytest.fixture
def requires_vector(vector_available: bool) -> None:
    if not vector_available:
        pytest.skip("pgvector extension is not installed on the test database")


@pytest.fixture
async def db_app(migrated_database: str) -> AsyncIterator[FastAPI]:
    # Limits are raised so the functional tests are not throttled; rate-limit behaviour
    # has its own tests. Redis is an in-process fake, so each test starts with empty counters.
    app = create_app(
        make_settings(
            database_url=migrated_database,
            rate_limit_anonymous=100_000,
            rate_limit_user=100_000,
            rate_limit_admin=100_000,
        )
    )
    app.state.redis = FakeAsyncRedis()
    engine = app.state.engine
    async with engine.begin() as conn:
        existing = set(
            (await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))).scalars()
        )
        present = [t for t in DATA_TABLES if t in existing]
        if present:
            await conn.execute(text("TRUNCATE " + ", ".join(present) + " RESTART IDENTITY CASCADE"))
    yield app
    await engine.dispose()


@pytest.fixture
async def db_client(db_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=db_app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


@pytest.fixture
async def db_session(db_app: FastAPI) -> AsyncIterator[AsyncSession]:
    async with db_app.state.session_factory() as session:
        yield session


# --- RAG fixtures -----------------------------------------------------------------
# A database-backed app with fake AI components. Ingestion runs inline; vectors live in an
# in-memory store (the pgvector store is exercised separately, when pgvector is installed).


from dataclasses import dataclass

from app.embeddings.service import EmbeddingService
from app.rag.retrieval import InMemoryVectorStore
from app.services.answer_cache import AnswerCache
from app.services.ingestion import IngestionService
from app.services.queue import InlineIngestionQueue
from app.services.runtime import RagRuntime
from app.services.storage import FileStorage
from tests.helpers import FakeEmbeddingProvider, FakeLLM

REFUND_ANSWER = "Refunds are processed within 5 to 7 business days [1]."


@dataclass
class RagParts:
    app: FastAPI
    llm: FakeLLM
    store: InMemoryVectorStore


@pytest.fixture
def fake_llm() -> FakeLLM:
    return FakeLLM(REFUND_ANSWER)


@pytest.fixture
async def rag_app(db_app: FastAPI, tmp_path: Path, fake_llm: FakeLLM) -> AsyncIterator[RagParts]:
    store = InMemoryVectorStore()
    embeddings = EmbeddingService(FakeEmbeddingProvider(), batch_size=8)
    db_app.state.rag = RagRuntime(
        llm=fake_llm,
        embeddings=embeddings,
        vector_store_factory=lambda session: store,
        cache=AnswerCache(db_app.state.redis, ttl_seconds=3600, model=fake_llm.model),
    )
    db_app.state.storage = FileStorage(tmp_path / "uploads")
    settings = db_app.state.settings

    async def runner(document_id) -> None:  # type: ignore[no-untyped-def]
        async with db_app.state.session_factory() as session:
            await IngestionService(
                session,
                db_app.state.storage,
                embeddings,
                db_app.state.http,
                chunk_max_chars=settings.chunk_max_chars,
                chunk_overlap_chars=settings.chunk_overlap_chars,
                store=store,
            ).run(document_id)

    db_app.state.queue = InlineIngestionQueue(runner)
    yield RagParts(app=db_app, llm=fake_llm, store=store)
