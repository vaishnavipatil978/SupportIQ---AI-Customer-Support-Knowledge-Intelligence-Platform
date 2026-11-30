"""Document ingestion: fetch (for URLs) -> parse -> clean -> chunk -> embed -> store.

Runs inside the worker. Each stage updates `progress` so the frontend can show movement.
Re-ingesting a document replaces its chunks in one transaction, so retries are safe.

Failures are not swallowed: the full exception is logged with its traceback, and the
document is marked FAILED with a stable error code and a message that is safe to show.
"""

import logging
from urllib.parse import urljoin, urlsplit, urlunsplit
from uuid import UUID, uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.embeddings.service import EmbeddingService
from app.models.document import Document
from app.models.enums import DocumentStatus
from app.rag.chunking import Chunker
from app.rag.loaders import load_document
from app.rag.retrieval import StoredChunk
from app.repositories.knowledge import (
    DocumentRepository,
    KnowledgeBaseRepository,
    PgVectorStore,
)
from app.services.storage import FileStorage
from app.utils.file_validation import DocumentKind
from app.utils.url_guard import Resolver, system_resolver, validate_public_url

logger = logging.getLogger("app.ingestion")

MAX_FETCH_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
ALLOWED_FETCH_TYPES = ("text/html", "text/plain", "text/markdown", "application/xhtml+xml")


class IngestionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _pinned_request(current: str, address: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """Rewrite a URL so the connection goes to the address that was validated, not to a second
    DNS lookup. The Host header and TLS server name stay the original hostname, so virtual
    hosting and certificate checks behave as normal."""
    parts = urlsplit(current)
    host = parts.hostname or ""
    literal = f"[{address}]" if ":" in address else address
    netloc = literal + (f":{parts.port}" if parts.port else "")
    pinned_url = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
    headers = {"Host": parts.netloc}
    extensions = {"sni_hostname": host}
    return pinned_url, headers, extensions


async def fetch_public_url(
    client: httpx.AsyncClient, url: str, resolver: Resolver = system_resolver
) -> bytes:
    """Fetch a page while re-validating every redirect hop, pinning each hop to the validated
    address, and capping the body size."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        addresses = validate_public_url(current, resolver=resolver)
        pinned_url, headers, extensions = _pinned_request(current, addresses[0])
        async with client.stream(
            "GET",
            pinned_url,
            headers=headers,
            extensions=extensions,
            follow_redirects=False,
            timeout=15.0,
        ) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise IngestionError("FETCH_FAILED", "The page redirected without a destination")
                current = urljoin(current, location)
                continue
            if response.status_code >= 400:
                raise IngestionError("FETCH_FAILED", f"The page responded with status {response.status_code}")
            media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if media_type not in ALLOWED_FETCH_TYPES:
                raise IngestionError("FETCH_FAILED", "The page is not an HTML or text document")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_FETCH_BYTES:
                    raise IngestionError("FETCH_TOO_LARGE", "The page is larger than the 5 MB limit")
            return bytes(body)
    raise IngestionError("FETCH_FAILED", "The page redirected too many times")


class IngestionService:
    def __init__(
        self,
        session: AsyncSession,
        storage: FileStorage,
        embeddings: EmbeddingService,
        http: httpx.AsyncClient,
        *,
        chunk_max_chars: int,
        chunk_overlap_chars: int,
        store: PgVectorStore | None = None,
    ) -> None:
        self.session = session
        self.storage = storage
        self.embeddings = embeddings
        self.http = http
        self.chunker = Chunker(max_chars=chunk_max_chars, overlap_chars=chunk_overlap_chars)
        self.documents = DocumentRepository(session)
        self.kbs = KnowledgeBaseRepository(session)
        self.store = store or PgVectorStore(session)

    async def run(self, document_id: UUID) -> None:
        document = await self.documents.get(document_id)
        if document is None:
            logger.warning("ingestion skipped: document not found", extra={"fields": {"document_id": str(document_id)}})
            return

        document.status = DocumentStatus.PROCESSING.value
        document.progress = 5
        document.error_code = None
        document.error_message = None
        await self.session.commit()

        try:
            await self._process(document)
        except IngestionError as exc:
            await self._fail(document_id, exc.code, exc.message)
        except AppError as exc:
            logger.error("ingestion failed with application error",
                         extra={"fields": {"document_id": str(document_id), "error_code": exc.code}}, exc_info=exc)
            await self._fail(document_id, exc.code, "The document could not be processed right now")
        except Exception:
            logger.exception("ingestion failed", extra={"fields": {"document_id": str(document_id)}})
            await self._fail(document_id, "INGESTION_FAILED", "Unable to process document")

    async def _process(self, document: Document) -> None:
        if document.source_url:
            content = await fetch_public_url(self.http, document.source_url)
            await self.storage.save(document.storage_name, content)
            document.size_bytes = len(content)
        else:
            content = await self.storage.read(document.storage_name)
        await self._progress(document, 20)

        sections = await load_document(DocumentKind(document.kind), content)
        chunks = self.chunker.chunk_sections(sections)
        if not chunks:
            raise IngestionError("NO_TEXT", "No readable text was found in this document")
        await self._progress(document, 35)

        vectors = await self.embeddings.embed_documents([c.text for c in chunks])
        await self._progress(document, 85)

        stored = [
            StoredChunk(
                chunk_id=uuid4(),
                knowledge_base_id=document.knowledge_base_id,
                document_id=document.id,
                document_name=document.name,
                text=chunk.text,
                embedding=tuple(vector),
                section_title=chunk.section_title,
                page_number=chunk.page_number,
                source_url=document.source_url,
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        await self.store.replace_document(document.id, stored)

        document.status = DocumentStatus.READY.value
        document.progress = 100
        document.chunk_count = len(stored)
        kb = await self.kbs.get(document.knowledge_base_id)
        if kb is not None:
            kb.version += 1
        await self.session.commit()
        logger.info("ingestion completed",
                    extra={"fields": {"document_id": str(document.id), "chunks": len(stored)}})

    async def _progress(self, document: Document, value: int) -> None:
        document.progress = value
        await self.session.commit()

    async def _fail(self, document_id: UUID, code: str, message: str) -> None:
        await self.session.rollback()
        document = await self.documents.get(document_id)
        if document is None:
            return
        document.status = DocumentStatus.FAILED.value
        document.error_code = code
        document.error_message = message[:500]
        await self.session.commit()
