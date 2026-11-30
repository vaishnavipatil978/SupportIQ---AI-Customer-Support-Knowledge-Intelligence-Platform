"""Batching wrapper: splits large ingestion jobs into provider-sized requests."""

from collections.abc import Sequence

from app.embeddings.base import EmbeddingProvider


class EmbeddingService:
    def __init__(self, provider: EmbeddingProvider, batch_size: int) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self.provider = provider
        self.batch_size = batch_size

    @property
    def dimensions(self) -> int:
        return self.provider.dimensions

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            vectors.extend(await self.provider.embed_documents(batch))
        if len(vectors) != len(texts):
            raise RuntimeError("Embedding provider returned a different number of vectors")
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        return await self.provider.embed_query(text)
