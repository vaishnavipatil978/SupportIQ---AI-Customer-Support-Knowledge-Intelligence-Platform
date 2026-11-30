"""Demo seed: every bundled document must parse, and loading twice must not duplicate anything."""

from uuid import UUID

import httpx
import pytest

from app import seed as seed_module
from app.embeddings.service import EmbeddingService
from app.rag.chunking import Chunker
from app.rag.loaders import load_markdown
from app.rag.retrieval import InMemoryVectorStore
from app.services.ingestion import IngestionService
from app.services.storage import FileStorage
from tests.conftest import make_settings
from tests.helpers import FakeEmbeddingProvider

pytestmark = pytest.mark.db


def test_every_seed_document_parses_into_chunks() -> None:
    files = sorted(seed_module.SEED_DIR.glob("*.md"))

    assert len(files) == 7
    for path in files:
        sections = load_markdown(path.read_bytes())
        chunks = Chunker(max_chars=900, overlap_chars=120).chunk_sections(sections)
        assert sections, path.name
        assert chunks, path.name


async def test_seed_is_idempotent(db_app, migrated_database: str, tmp_path, monkeypatch) -> None:
    # db_app truncates the data tables, so the first run starts from an empty database.
    settings = make_settings(database_url=migrated_database, upload_dir=str(tmp_path / "uploads"))
    embeddings = EmbeddingService(FakeEmbeddingProvider(), batch_size=16)
    store = InMemoryVectorStore()

    async def ingest_with_fakes(document_id: UUID, settings=None) -> None:  # type: ignore[no-untyped-def]
        from app.db.session import create_engine, create_session_factory

        engine = create_engine(migrated_database)
        factory = create_session_factory(engine)
        try:
            async with factory() as session, httpx.AsyncClient() as http:
                await IngestionService(
                    session,
                    FileStorage(tmp_path / "uploads"),
                    embeddings,
                    http,
                    chunk_max_chars=900,
                    chunk_overlap_chars=120,
                    store=store,
                ).run(document_id)
        finally:
            await engine.dispose()

    monkeypatch.setattr(seed_module, "run_ingestion", ingest_with_fakes)

    first = await seed_module.seed_demo(settings, "seed-admin@example.com", "Seed Admin", "seed-admin-password")
    second = await seed_module.seed_demo(settings, "seed-admin@example.com", "Seed Admin", "seed-admin-password")

    assert first["documents"] == 7
    assert first["knowledge_bases"] == 1
    assert second["documents"] == 0
    assert second["skipped"] == 7
    assert second["knowledge_bases"] == 0
