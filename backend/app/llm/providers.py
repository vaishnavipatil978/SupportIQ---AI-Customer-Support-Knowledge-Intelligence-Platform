"""Streaming LLM adapters. Each adapter maps the provider's SSE wire format onto
`LLMChunk`. OpenRouter exposes the OpenAI wire format, so it reuses that adapter."""

import json
from collections.abc import AsyncIterator, Sequence

import httpx

from app.core.exceptions import ProviderUnavailableError
from app.llm.base import LLMChunk, LLMUsage
from app.rag.prompts import ChatMessage


async def _sse_data_lines(response: httpx.Response) -> AsyncIterator[str]:
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            yield line[5:].strip()


async def _ensure_ok(response: httpx.Response) -> None:
    if response.status_code >= 400:
        await response.aread()
        raise ProviderUnavailableError(f"LLM request failed with status {response.status_code}")


class OpenAICompatibleChat:
    """Chat completions in OpenAI streaming format (OpenAI, OpenRouter, compatible hosts)."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.name = name
        self.model = model
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}", **(extra_headers or {})}

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.0,
        max_output_tokens: int = 700,
    ) -> AsyncIterator[LLMChunk]:
        payload = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": temperature,
            "max_tokens": max_output_tokens,
        }
        try:
            async with self._client.stream(
                "POST", f"{self._base_url}/chat/completions", headers=self._headers, json=payload
            ) as response:
                await _ensure_ok(response)
                async for data in _sse_data_lines(response):
                    if data == "[DONE]":
                        break
                    event = json.loads(data)
                    usage = event.get("usage")
                    if usage:
                        yield LLMChunk(
                            usage=LLMUsage(
                                input_tokens=int(usage.get("prompt_tokens", 0)),
                                output_tokens=int(usage.get("completion_tokens", 0)),
                            )
                        )
                    for choice in event.get("choices") or []:
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            yield LLMChunk(text=text)
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError("LLM provider could not be reached") from exc


class GeminiChat:
    """Gemini `streamGenerateContent` with SSE output."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        api_key: str,
        model: str,
    ) -> None:
        self.name = "gemini"
        self.model = model
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.0,
        max_output_tokens: int = 700,
    ) -> AsyncIterator[LLMChunk]:
        system_parts = [{"text": m.content} for m in messages if m.role == "system"]
        contents = [
            {
                "role": "model" if m.role == "assistant" else "user",
                "parts": [{"text": m.content}],
            }
            for m in messages
            if m.role != "system"
        ]
        payload: dict[str, object] = {
            "contents": contents,
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_output_tokens},
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}

        url = f"{self._base_url}/models/{self.model}:streamGenerateContent"
        try:
            async with self._client.stream(
                "POST", url, params={"alt": "sse"}, headers={"x-goog-api-key": self._api_key}, json=payload
            ) as response:
                await _ensure_ok(response)
                async for data in _sse_data_lines(response):
                    event = json.loads(data)
                    for candidate in event.get("candidates") or []:
                        parts = (candidate.get("content") or {}).get("parts") or []
                        text = "".join(part.get("text", "") for part in parts)
                        if text:
                            yield LLMChunk(text=text)
                    metadata = event.get("usageMetadata")
                    if metadata:
                        yield LLMChunk(
                            usage=LLMUsage(
                                input_tokens=int(metadata.get("promptTokenCount", 0)),
                                output_tokens=int(metadata.get("candidatesTokenCount", 0)),
                            )
                        )
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError("LLM provider could not be reached") from exc
