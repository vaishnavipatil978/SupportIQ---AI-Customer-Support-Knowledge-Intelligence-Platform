"""Knowledge bases and documents: management, upload validation and status.

Heavy work (parsing, chunking, embedding) never happens here. Uploads are stored and
enqueued; the ingestion worker processes them in the background.
"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import ConflictError, NotFoundError
from app.models.document import Document
from app.models.enums import DocumentStatus
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User
from app.repositories.audit import AuditRepository
from app.repositories.knowledge import DocumentRepository, KnowledgeBaseRepository
from app.services.queue import IngestionQueue
from app.services.storage import FileStorage
from app.utils.file_validation import DocumentKind, validate_upload
from app.utils.url_guard import validate_public_url


class KnowledgeBaseService:
    def __init__(self, session: AsyncSession, storage: FileStorage, queue: IngestionQueue, settings: Settings) -> None:
        self.session = session
        self.storage = storage
        self.queue = queue
        self.settings = settings
        self.kbs = KnowledgeBaseRepository(session)
        self.docs = DocumentRepository(session)
        self.audit = AuditRepository(session)

    # --- knowledge bases ----------------------------------------------------

    async def create(self, *, actor: User, name: str, description: str | None) -> KnowledgeBase:
        cleaned = name.strip()
        if await self.kbs.get_by_name(cleaned) is not None:
            raise ConflictError("A knowledge base with this name already exists")
        kb = KnowledgeBase(name=cleaned, description=description, version=1, created_by=actor.id)
        try:
            await self.kbs.add(kb)
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictError("A knowledge base with this name already exists") from exc
        await self.audit.record("knowledge_base.created", actor_id=actor.id, target_type="knowledge_base",
                                target_id=str(kb.id), details={"name": cleaned})
        await self.session.commit()
        return kb

    async def get(self, kb_id: UUID) -> KnowledgeBase:
        kb = await self.kbs.get(kb_id)
        if kb is None:
            raise NotFoundError("Knowledge base not found")
        return kb

    async def list_bases(self, *, limit: int, offset: int) -> tuple[list[KnowledgeBase], int]:
        return await self.kbs.list_page(limit=limit, offset=offset)

    async def update(self, *, actor: User, kb_id: UUID, name: str | None, description: str | None,
                     description_set: bool) -> KnowledgeBase:
        kb = await self.get(kb_id)
        if name is not None and name.strip() != kb.name:
            if await self.kbs.get_by_name(name.strip()) is not None:
                raise ConflictError("A knowledge base with this name already exists")
            kb.name = name.strip()
        if description_set:
            kb.description = description
        await self.audit.record("knowledge_base.updated", actor_id=actor.id, target_type="knowledge_base",
                                target_id=str(kb.id))
        await self.session.commit()
        return kb

    async def delete(self, *, actor: User, kb_id: UUID) -> None:
        kb = await self.get(kb_id)
        documents, _ = await self.docs.list_for_kb(kb_id, limit=10_000, offset=0)
        for document in documents:
            await self.storage.delete(document.storage_name)
        await self.kbs.delete(kb)
        await self.audit.record("knowledge_base.deleted", actor_id=actor.id, target_type="knowledge_base",
                                target_id=str(kb_id))
        await self.session.commit()

    # --- documents ------------------------------------------------------------

    async def upload_file(self, *, actor: User, kb_id: UUID, filename: str, content: bytes) -> Document:
        await self.get(kb_id)
        upload = validate_upload(filename, content, max_bytes=self.settings.max_upload_bytes)
        storage_name = upload.storage_name
        await self.storage.save(storage_name, content)
        document = Document(
            knowledge_base_id=kb_id,
            name=upload.display_name,
            kind=upload.kind.value,
            storage_name=storage_name,
            size_bytes=len(content),
            status=DocumentStatus.PENDING.value,
            progress=0,
            chunk_count=0,
            uploaded_by=actor.id,
        )
        return await self._persist_and_enqueue(actor, document)

    async def upload_url(self, *, actor: User, kb_id: UUID, url: str, name: str | None) -> Document:
        await self.get(kb_id)
        validate_public_url(url)  # fail fast; the worker validates again before fetching
        display = (name or url)[:255]
        document = Document(
            knowledge_base_id=kb_id,
            name=display,
            kind=DocumentKind.HTML.value,
            storage_name=f"{uuid4().hex}.html",
            size_bytes=0,
            source_url=url,
            status=DocumentStatus.PENDING.value,
            progress=0,
            chunk_count=0,
            uploaded_by=actor.id,
        )
        return await self._persist_and_enqueue(actor, document)

    async def _persist_and_enqueue(self, actor: User, document: Document) -> Document:
        await self.docs.add(document)
        await self.audit.record("document.uploaded", actor_id=actor.id, target_type="document",
                                target_id=str(document.id),
                                details={"knowledge_base_id": str(document.knowledge_base_id)})
        await self.session.commit()
        await self.queue.enqueue(document.id)
        return document

    async def get_document(self, kb_id: UUID, document_id: UUID) -> Document:
        document = await self.docs.get(document_id)
        if document is None or document.knowledge_base_id != kb_id:
            raise NotFoundError("Document not found")
        return document

    async def list_documents(self, kb_id: UUID, *, limit: int, offset: int) -> tuple[list[Document], int]:
        await self.get(kb_id)
        return await self.docs.list_for_kb(kb_id, limit=limit, offset=offset)

    async def delete_document(self, *, actor: User, kb_id: UUID, document_id: UUID) -> None:
        document = await self.get_document(kb_id, document_id)
        kb = await self.get(kb_id)
        await self.storage.delete(document.storage_name)
        await self.docs.delete(document)
        kb.version += 1  # answers depending on this document must not be served from cache
        await self.audit.record("document.deleted", actor_id=actor.id, target_type="document",
                                target_id=str(document_id))
        await self.session.commit()

    @staticmethod
    def now() -> datetime:
        return datetime.now(UTC)
