"""Builds the AI runtime and ingestion dependencies from settings.

Returns None for a component whose API key is not configured. The application still
starts, and the endpoints that need that component answer 503 with a clear message,
instead of failing later on the first request.
"""

import httpx
from redis.asyncio import Redis

from app.core.config import Settings
from app.embeddings.providers import GeminiEmbeddings, OpenAICompatibleEmbeddings
from app.embeddings.service import EmbeddingService
from app.llm.factory import build_llm_provider
from app.models.document import EMBEDDING_DIMENSIONS
from app.repositories.knowledge import PgVectorStore
from app.services.answer_cache import AnswerCache
from app.services.runtime import RagRuntime


class ConfigurationError(RuntimeError):
    """Raised at startup when settings are inconsistent with the database schema."""


def validate_schema_settings(settings: Settings) -> None:
    if settings.embedding_dimensions != EMBEDDING_DIMENSIONS:
        raise ConfigurationError(
            f"EMBEDDING_DIMENSIONS={settings.embedding_dimensions} does not match the database "
            f"vector column ({EMBEDDING_DIMENSIONS}). Changing it requires a migration."
        )


def build_embedding_service(settings: Settings, client: httpx.AsyncClient) -> EmbeddingService | None:
    if settings.embedding_api_key is None:
        return None
    api_key = settings.embedding_api_key.get_secret_value()
    if settings.embedding_provider == "gemini":
        provider = GeminiEmbeddings(
            client,
            base_url=settings.embedding_base_url or "https://generativelanguage.googleapis.com/v1beta",
            api_key=api_key,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )
    else:
        base = settings.embedding_base_url or (
            "https://openrouter.ai/api/v1" if settings.embedding_provider == "openrouter" else "https://api.openai.com/v1"
        )
        provider = OpenAICompatibleEmbeddings(
            client,
            base_url=base,
            api_key=api_key,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )
    return EmbeddingService(provider, batch_size=settings.embedding_batch_size)


def build_rag_runtime(settings: Settings, client: httpx.AsyncClient, redis: Redis | None) -> RagRuntime | None:
    embeddings = build_embedding_service(settings, client)
    if settings.llm_api_key is None or embeddings is None:
        return None
    cache = (
        AnswerCache(redis, ttl_seconds=settings.answer_cache_ttl_seconds, model=settings.llm_model)
        if redis is not None
        else None
    )
    return RagRuntime(
        llm=build_llm_provider(settings, client),
        embeddings=embeddings,
        vector_store_factory=PgVectorStore,
        cache=cache,
    )
