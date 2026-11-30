"""LLM provider abstraction. The RAG pipeline depends only on `LLMProvider`."""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from app.rag.prompts import ChatMessage


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int
    output_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class LLMChunk:
    """One streamed piece of output. `usage` is set only on the final chunk, when the
    provider reports it."""

    text: str = ""
    usage: LLMUsage | None = None


class LLMProvider(Protocol):
    name: str
    model: str

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.0,
        max_output_tokens: int = 700,
    ) -> AsyncIterator[LLMChunk]: ...
