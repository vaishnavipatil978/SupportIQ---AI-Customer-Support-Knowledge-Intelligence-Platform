"""Builds the configured LLM and embedding providers. Selection is purely by settings."""

import httpx

from app.core.config import Settings
from app.embeddings.base import EmbeddingProvider
from app.embeddings.providers import GeminiEmbeddings, OpenAICompatibleEmbeddings
from app.llm.base import LLMProvider
from app.llm.providers import GeminiChat, OpenAICompatibleChat

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
}


class ProviderConfigurationError(RuntimeError):
    """Raised at startup when provider settings are incomplete."""


def _base_url(provider: str, override: str | None) -> str:
    return override or DEFAULT_BASE_URLS[provider]


def build_llm_provider(settings: Settings, client: httpx.AsyncClient) -> LLMProvider:
    if settings.llm_api_key is None:
        raise ProviderConfigurationError("LLM_API_KEY is required")
    api_key = settings.llm_api_key.get_secret_value()
    base_url = _base_url(settings.llm_provider, settings.llm_base_url)
    if settings.llm_provider == "gemini":
        return GeminiChat(client, base_url=base_url, api_key=api_key, model=settings.llm_model)
    extra = {"X-Title": settings.app_name} if settings.llm_provider == "openrouter" else None
    return OpenAICompatibleChat(
        client,
        name=settings.llm_provider,
        base_url=base_url,
        api_key=api_key,
        model=settings.llm_model,
        extra_headers=extra,
    )


def build_embedding_provider(settings: Settings, client: httpx.AsyncClient) -> EmbeddingProvider:
    if settings.embedding_api_key is None:
        raise ProviderConfigurationError("EMBEDDING_API_KEY is required")
    api_key = settings.embedding_api_key.get_secret_value()
    base_url = _base_url(settings.embedding_provider, settings.embedding_base_url)
    if settings.embedding_provider == "gemini":
        return GeminiEmbeddings(
            client,
            base_url=base_url,
            api_key=api_key,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )
    return OpenAICompatibleEmbeddings(
        client,
        base_url=base_url,
        api_key=api_key,
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
    )
