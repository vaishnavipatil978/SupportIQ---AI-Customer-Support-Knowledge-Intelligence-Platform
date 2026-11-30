"""Loads the ShopSphere demo knowledge base: documents in `seed/`, ingested through the same
path as uploads. Safe to run more than once: existing documents and accounts are reused.

Run from the backend directory:
    python -m app.cli seed-demo
"""

import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.core.config import Settings
from app.core.exceptions import ConflictError
from app.db.session import create_engine, create_session_factory
from app.models.document import Document
from app.models.enums import UserRole
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User
from app.services.auth import AuthService
from app.services.knowledge import KnowledgeBaseService
from app.services.queue import InlineIngestionQueue
from app.services.storage import FileStorage
from app.workers.ingestion_job import run_ingestion

logger = logging.getLogger("app.seed")

SEED_DIR = Path(__file__).resolve().parent.parent / "seed"
KB_NAME = "ShopSphere Support"


async def seed_demo(settings: Settings, admin_email: str, admin_name: str, admin_password: str) -> dict[str, int]:
    """Returns counts of what was created, so the command can report the result."""
    engine = create_engine(settings.database_url)
    factory = create_session_factory(engine)
    created = {"accounts": 0, "knowledge_bases": 0, "documents": 0, "skipped": 0}
    try:
        async with factory() as session:
            admin = (await session.execute(select(User).where(User.email == admin_email.lower()))).scalar_one_or_none()
            if admin is None:
                admin = await AuthService(session, settings).create_staff_account(
                    email=admin_email, full_name=admin_name, password=admin_password, role=UserRole.ADMIN
                )
                created["accounts"] += 1

            kb = (await session.execute(select(KnowledgeBase).where(KnowledgeBase.name == KB_NAME))).scalar_one_or_none()
            if kb is None:
                kb = KnowledgeBase(name=KB_NAME, description="Demo support documentation for the ShopSphere store.",
                                   version=1, created_by=admin.id)
                session.add(kb)
                await session.flush()
                created["knowledge_bases"] += 1
            kb_id: UUID = kb.id
            await session.commit()

        # Uploads run ingestion inline, so each document reaches READY before the next one.
        async def ingest(document_id: UUID) -> None:
            await run_ingestion(document_id, settings=settings)

        async with factory() as session:
            service = KnowledgeBaseService(
                session,
                FileStorage(settings.upload_dir),
                InlineIngestionQueue(ingest),
                settings,
            )
            admin = await session.get(User, admin.id)
            assert admin is not None
            existing = set(
                (await session.execute(select(Document.name).where(Document.knowledge_base_id == kb_id))).scalars()
            )
            for path in sorted(SEED_DIR.glob("*.md")):
                if path.name in existing:
                    created["skipped"] += 1
                    continue
                try:
                    await service.upload_file(actor=admin, kb_id=kb_id, filename=path.name,
                                             content=path.read_bytes())
                except ConflictError:
                    created["skipped"] += 1
                    continue
                created["documents"] += 1
    finally:
        await engine.dispose()
    return created
