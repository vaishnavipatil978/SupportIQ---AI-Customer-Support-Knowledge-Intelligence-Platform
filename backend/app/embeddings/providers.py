"""Concrete embedding providers over HTTP. Each validates returned dimensions so a
misconfigured model cannot write vectors of the wrong size into the index."""

from collections.abc import Sequence

import httpx

from app.core.exceptions import ProviderUnavailableError


class _BaseHTTPEmbeddings:
    def __init__(self, client: httpx.AsyncClient, *, model: str, dimensions: int) -> None:
        self._client = client
        self.model = model
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _check_dimensions(self, vectors: list[list[float]]) -> list[list[float]]:
        for vector in vectors:
            if len(vector) != self._dimensions:
                raise ProviderUnavailableError(
                    "Embedding model returned an unexpected vector size",
                    code="EMBEDDING_DIMENSION_MISMATCH",
                )
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self.embed_documents([text])
        return vectors[0]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        raise NotImplementedError

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.status_code >= 400:
            raise ProviderUnavailableError(f"Embedding request failed with status {response.status_code}")


class OpenAICompatibleEmbeddings(_BaseHTTPEmbeddings):
    """Works with OpenAI and any OpenAI-compatible service, including OpenRouter."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        api_key: str,
        model: str,
        dimensions: int,
    ) -> None:
        super().__init__(client, model=model, dimensions=dimensions)
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            response = await self._client.post(
                f"{self._base_url}/embeddings",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={"model": self.model, "input": list(texts), "dimensions": self._dimensions},
            )
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError("Embedding provider could not be reached") from exc
        self._raise_for_status(response)
        data = response.json()["data"]
        ordered = sorted(data, key=lambda item: item["index"])
        return self._check_dimensions([item["embedding"] for item in ordered])


class GeminiEmbeddings(_BaseHTTPEmbeddings):
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        api_key: str,
        model: str,
        dimensions: int,
    ) -> None:
        super().__init__(client, model=model, dimensions=dimensions)
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model_path = self.model if self.model.startswith("models/") else f"models/{self.model}"
        requests = [
            {
                "model": model_path,
                "content": {"parts": [{"text": text}]},
                "outputDimensionality": self._dimensions,
            }
            for text in texts
        ]
        try:
            response = await self._client.post(
                f"{self._base_url}/{model_path}:batchEmbedContents",
                headers={"x-goog-api-key": self._api_key},
                json={"requests": requests},
            )
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError("Embedding provider could not be reached") from exc
        self._raise_for_status(response)
        vectors = [item["values"] for item in response.json()["embeddings"]]
        return self._check_dimensions(vectors)
