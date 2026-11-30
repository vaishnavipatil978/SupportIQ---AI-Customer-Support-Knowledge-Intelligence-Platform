"""Knowledge-base, document and chunk persistence, including the pgvector store."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document, DocumentChunk
from app.models.knowledge_base import KnowledgeBase
from app.rag.retrieval import RetrievedChunk, StoredChunk


class KnowledgeBaseRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, kb_id: UUID) -> KnowledgeBase | None:
        return await self.session.get(KnowledgeBase, kb_id)

    async def get_by_name(self, name: str) -> KnowledgeBase | None:
        result = await self.session.execute(select(KnowledgeBase).where(KnowledgeBase.name == name))
        return result.scalar_one_or_none()

    async def list_page(self, *, limit: int, offset: int) -> tuple[list[KnowledgeBase], int]:
        total = await self.session.scalar(select(func.count()).select_from(KnowledgeBase))
        result = await self.session.execute(
            select(KnowledgeBase).order_by(KnowledgeBase.name).limit(limit).offset(offset)
        )
        return list(result.scalars().all()), int(total or 0)

    async def add(self, kb: KnowledgeBase) -> KnowledgeBase:
        self.session.add(kb)
        await self.session.flush()
        return kb

    async def delete(self, kb: KnowledgeBase) -> None:
        await self.session.delete(kb)


class DocumentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, document_id: UUID) -> Document | None:
        return await self.session.get(Document, document_id)

    async def list_for_kb(self, kb_id: UUID, *, limit: int, offset: int) -> tuple[list[Document], int]:
        total = await self.session.scalar(
            select(func.count()).select_from(Document).where(Document.knowledge_base_id == kb_id)
        )
        result = await self.session.execute(
            select(Document)
            .where(Document.knowledge_base_id == kb_id)
            .order_by(Document.created_at, Document.id)
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), int(total or 0)

    async def add(self, document: Document) -> Document:
        self.session.add(document)
        await self.session.flush()
        return document

    async def delete(self, document: Document) -> None:
        await self.session.delete(document)


class PgVectorStore:
    """`VectorStore` implementation backed by the document_chunks table."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def replace_document(self, document_id: UUID, chunks: Sequence[StoredChunk]) -> None:
        await self.session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
        self.session.add_all(
            DocumentChunk(
                id=chunk.chunk_id,
                document_id=chunk.document_id,
                knowledge_base_id=chunk.knowledge_base_id,
                chunk_index=index,
                text=chunk.text,
                section_title=chunk.section_title,
                page_number=chunk.page_number,
                source_url=chunk.source_url,
                char_count=len(chunk.text),
                token_count=max(1, len(chunk.text) // 4),
                embedding=list(chunk.embedding),
            )
            for index, chunk in enumerate(chunks)
        )
        await self.session.flush()

    async def count_for_document(self, document_id: UUID) -> int:
        count = await self.session.scalar(
            select(func.count()).select_from(DocumentChunk).where(DocumentChunk.document_id == document_id)
        )
        return int(count or 0)

    async def search(
        self, knowledge_base_id: UUID, query_embedding: Sequence[float], limit: int
    ) -> list[RetrievedChunk]:
        distance = DocumentChunk.embedding.cosine_distance(list(query_embedding))
        result = await self.session.execute(
            select(DocumentChunk, Document.name, distance.label("distance"))
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(DocumentChunk.knowledge_base_id == knowledge_base_id)
            .order_by(distance)
            .limit(limit)
        )
        return [
            RetrievedChunk(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                document_name=name,
                text=chunk.text,
                score=1.0 - float(dist),
                section_title=chunk.section_title,
                page_number=chunk.page_number,
                source_url=chunk.source_url,
            )
            for chunk, name, dist in result.all()
        ]

    async def add(self, chunks: Sequence[StoredChunk]) -> None:
        if not chunks:
            return
        self.session.add_all(
            DocumentChunk(
                id=c.chunk_id,
                document_id=c.document_id,
                knowledge_base_id=c.knowledge_base_id,
                chunk_index=i,
                text=c.text,
                section_title=c.section_title,
                page_number=c.page_number,
                source_url=c.source_url,
                char_count=len(c.text),
                token_count=max(1, len(c.text) // 4),
                embedding=list(c.embedding),
            )
            for i, c in enumerate(chunks)
        )
        await self.session.flush()
