"""Embedding provider abstraction. Retrieval and ingestion depend only on this protocol."""

from collections.abc import Sequence
from typing import Protocol


class EmbeddingProvider(Protocol):
    @property
    def dimensions(self) -> int: ...

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed passages to be stored. Must return one vector per input, in order."""
        ...

    async def embed_query(self, text: str) -> list[float]:
        """Embed a user query for search."""
        ...
