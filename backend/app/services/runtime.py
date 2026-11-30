"""Runtime dependencies that the application builds once at startup.

Grouping them in one object keeps route handlers and services free of construction
logic, and lets tests substitute fakes for the LLM, embeddings, vector store and cache.
"""

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.embeddings.service import EmbeddingService
from app.llm.base import LLMProvider
from app.rag.retrieval import VectorStore
from app.services.answer_cache import AnswerCache

VectorStoreFactory = Callable[[AsyncSession], VectorStore]


@dataclass
class RagRuntime:
    llm: LLMProvider
    embeddings: EmbeddingService
    vector_store_factory: VectorStoreFactory
    cache: AnswerCache | None = None
