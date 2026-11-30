"""Retrieval: vector search behind an interface, similarity threshold and reranking.

`VectorStore` is the seam where the PostgreSQL/pgvector implementation plugs in.
`InMemoryVectorStore` implements the same contract for unit tests and offline use.
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from app.embeddings.base import EmbeddingProvider


@dataclass(frozen=True)
class StoredChunk:
    chunk_id: UUID
    knowledge_base_id: UUID
    document_id: UUID
    document_name: str
    text: str
    embedding: tuple[float, ...]
    section_title: str | None = None
    page_number: int | None = None
    source_url: str | None = None


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: UUID
    document_id: UUID
    document_name: str
    text: str
    score: float
    section_title: str | None = None
    page_number: int | None = None
    source_url: str | None = None


class VectorStore(Protocol):
    async def replace_document(self, document_id: UUID, chunks: Sequence[StoredChunk]) -> None:
        """Atomically replace every chunk of one document (re-ingestion is idempotent)."""
        ...

    async def count_for_document(self, document_id: UUID) -> int: ...

    async def search(
        self, knowledge_base_id: UUID, query_embedding: Sequence[float], limit: int
    ) -> list[RetrievedChunk]: ...


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        raise ValueError("Embedding dimensions do not match")
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


@dataclass
class InMemoryVectorStore:
    _chunks: list[StoredChunk] = field(default_factory=list)

    async def add(self, chunks: Sequence[StoredChunk]) -> None:
        self._chunks.extend(chunks)

    async def replace_document(self, document_id: UUID, chunks: Sequence[StoredChunk]) -> None:
        self._chunks = [c for c in self._chunks if c.document_id != document_id]
        self._chunks.extend(chunks)

    async def count_for_document(self, document_id: UUID) -> int:
        return sum(1 for c in self._chunks if c.document_id == document_id)

    async def search(
        self, knowledge_base_id: UUID, query_embedding: Sequence[float], limit: int
    ) -> list[RetrievedChunk]:
        scored = [
            (cosine_similarity(query_embedding, chunk.embedding), chunk)
            for chunk in self._chunks
            if chunk.knowledge_base_id == knowledge_base_id
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [
            RetrievedChunk(
                chunk_id=chunk.chunk_id,
                document_id=chunk.document_id,
                document_name=chunk.document_name,
                text=chunk.text,
                score=score,
                section_title=chunk.section_title,
                page_number=chunk.page_number,
                source_url=chunk.source_url,
            )
            for score, chunk in scored[:limit]
        ]


_TOKEN = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    ["a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from", "how", "i", "if", "in", "is", "it", "my", "of", "on", "or", "our", "so", "that", "the", "this", "to", "what", "when", "where", "which", "who", "why", "will", "with", "you", "your"]
)


def _terms(text: str) -> set[str]:
    return {t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS and len(t) > 1}


class LexicalReranker:
    """Second-stage ordering that blends the vector score with query-term overlap.

    Vector similarity can rank a passage that is topically close but does not contain
    the specific terms the customer used. Blending in exact term coverage corrects for
    that on short support questions."""

    def __init__(self, vector_weight: float = 0.7) -> None:
        if not 0 <= vector_weight <= 1:
            raise ValueError("vector_weight must be between 0 and 1")
        self.vector_weight = vector_weight

    def rerank(self, query: str, candidates: list[RetrievedChunk], top_n: int) -> list[RetrievedChunk]:
        query_terms = _terms(query)
        rescored: list[tuple[float, RetrievedChunk]] = []
        for candidate in candidates:
            if query_terms:
                coverage = len(query_terms & _terms(candidate.text)) / len(query_terms)
            else:
                coverage = 0.0
            blended = self.vector_weight * candidate.score + (1 - self.vector_weight) * coverage
            rescored.append((blended, candidate))
        rescored.sort(key=lambda pair: pair[0], reverse=True)
        return [
            RetrievedChunk(
                chunk_id=c.chunk_id,
                document_id=c.document_id,
                document_name=c.document_name,
                text=c.text,
                score=c.score,
                section_title=c.section_title,
                page_number=c.page_number,
                source_url=c.source_url,
            )
            for _, c in rescored[:top_n]
        ]


class Retriever:
    def __init__(
        self,
        embeddings: EmbeddingProvider,
        store: VectorStore,
        *,
        top_k: int,
        similarity_threshold: float,
        rerank_top_k: int,
        reranker: LexicalReranker | None = None,
    ) -> None:
        self.embeddings = embeddings
        self.store = store
        self.top_k = top_k
        self.similarity_threshold = similarity_threshold
        self.rerank_top_k = rerank_top_k
        self.reranker = reranker or LexicalReranker()

    async def retrieve(self, knowledge_base_id: UUID, query: str) -> list[RetrievedChunk]:
        normalised = " ".join(query.split())
        query_vector = await self.embeddings.embed_query(normalised)
        candidates = await self.store.search(knowledge_base_id, query_vector, self.top_k)
        relevant = [c for c in candidates if c.score >= self.similarity_threshold]
        if not relevant:
            return []
        return self.reranker.rerank(normalised, relevant, self.rerank_top_k)
