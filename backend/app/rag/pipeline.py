"""RAG pipeline: retrieval -> screening -> confidence gate -> prompt -> streamed LLM ->
citation validation. Emits typed events so the transport layer (SSE) stays independent
of the pipeline logic.

Cancellation: if the consumer stops iterating (client disconnect), the generator is
closed, and the `finally` block closes the upstream LLM stream so no further tokens
are generated or billed."""

import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from app.core.exceptions import AppError
from app.llm.base import LLMProvider, LLMUsage
from app.rag.context import ContextBuilder
from app.rag.grounding import (
    Citation,
    CitationService,
    ConfidenceLevel,
    assess_confidence,
    build_retrieval_query,
    select_history,
)
from app.rag.prompts import ChatMessage, PromptManager, detect_prompt_injection
from app.rag.retrieval import RetrievedChunk, Retriever

logger = logging.getLogger("app.rag")

FALLBACK_MESSAGE = (
    "Based on the available knowledge base, I don't have enough information to answer this "
    "reliably. Would you like me to escalate this to a support representative?"
)


@dataclass(frozen=True)
class PipelineConfig:
    confidence_threshold: float
    max_context_tokens: int
    max_output_tokens: int = 700
    temperature: float = 0.0
    history_max_turns: int = 6
    history_max_tokens: int = 800


@dataclass(frozen=True)
class RetrievalEvent:
    type: Literal["retrieval"]
    confidence: ConfidenceLevel
    score: float
    source_count: int


@dataclass(frozen=True)
class TokenEvent:
    type: Literal["token"]
    text: str


@dataclass(frozen=True)
class ErrorEvent:
    type: Literal["error"]
    code: str
    message: str


@dataclass(frozen=True)
class DoneEvent:
    type: Literal["done"]
    answer: str
    citations: list[Citation]
    confidence: ConfidenceLevel
    fallback: bool
    grounded: bool
    incomplete: bool
    usage: LLMUsage | None
    flagged_chunks: int
    latency_ms: float
    retrieval_ms: float
    llm_ms: float
    model: str | None
    provider: str | None


PipelineEvent = RetrievalEvent | TokenEvent | ErrorEvent | DoneEvent


@dataclass
class _Trace:
    started: float = field(default_factory=time.perf_counter)


class RAGPipeline:
    def __init__(
        self,
        *,
        retriever: Retriever,
        llm: LLMProvider,
        config: PipelineConfig,
        prompts: PromptManager | None = None,
        citations: CitationService | None = None,
    ) -> None:
        self.retriever = retriever
        self.llm = llm
        self.config = config
        self.prompts = prompts or PromptManager()
        self.citations = citations or CitationService()
        self._context = ContextBuilder(config.max_context_tokens)

    async def answer(
        self,
        knowledge_base_id: UUID,
        question: str,
        history: list[ChatMessage] | None = None,
    ) -> AsyncIterator[PipelineEvent]:
        history = select_history(
            history or [],
            max_turns=self.config.history_max_turns,
            max_tokens=self.config.history_max_tokens,
        )
        trace = _Trace()

        retrieval_started = time.perf_counter()
        query = build_retrieval_query(question, history)
        retrieved = await self.retriever.retrieve(knowledge_base_id, query)
        retrieval_ms = (time.perf_counter() - retrieval_started) * 1000

        safe_sources, flagged = self._screen(retrieved)
        selected = self._context.select(safe_sources)
        assessment = assess_confidence(selected)

        yield RetrievalEvent(
            type="retrieval",
            confidence=assessment.level,
            score=assessment.score,
            source_count=len(selected),
        )

        if not selected or assessment.score < self.config.confidence_threshold:
            yield TokenEvent(type="token", text=FALLBACK_MESSAGE)
            yield self._done(
                trace,
                answer=FALLBACK_MESSAGE,
                citations=[],
                confidence=assessment.level,
                fallback=True,
                grounded=False,
                incomplete=False,
                usage=None,
                flagged=flagged,
                retrieval_ms=retrieval_ms,
                llm_ms=0.0,
            )
            return

        messages = self.prompts.build_messages(question, selected, history)
        pieces: list[str] = []
        usage: LLMUsage | None = None
        incomplete = False
        llm_started = time.perf_counter()
        stream = self.llm.stream(
            messages,
            temperature=self.config.temperature,
            max_output_tokens=self.config.max_output_tokens,
        )
        try:
            async for chunk in stream:
                if chunk.text:
                    pieces.append(chunk.text)
                    yield TokenEvent(type="token", text=chunk.text)
                if chunk.usage is not None:
                    usage = chunk.usage
        except AppError as exc:
            incomplete = True
            logger.warning("llm stream failed", extra={"fields": {"error_code": exc.code}})
            yield ErrorEvent(type="error", code=exc.code, message=exc.message)
        finally:
            await stream.aclose()
        llm_ms = (time.perf_counter() - llm_started) * 1000

        answer, citations = self.citations.validate("".join(pieces), selected)
        yield self._done(
            trace,
            answer=answer,
            citations=citations,
            confidence=assessment.level,
            fallback=False,
            grounded=bool(citations),
            incomplete=incomplete,
            usage=usage,
            flagged=flagged,
            retrieval_ms=retrieval_ms,
            llm_ms=llm_ms,
        )

    def _screen(self, chunks: list[RetrievedChunk]) -> tuple[list[RetrievedChunk], int]:
        """Drop chunks whose text looks like an instruction injection attempt."""
        safe: list[RetrievedChunk] = []
        flagged = 0
        for chunk in chunks:
            findings = detect_prompt_injection(chunk.text)
            if findings:
                flagged += 1
                logger.warning(
                    "prompt injection pattern in retrieved chunk",
                    extra={"fields": {"chunk_id": str(chunk.chunk_id), "labels": [f.label for f in findings]}},
                )
                continue
            safe.append(chunk)
        return safe, flagged

    def _done(
        self,
        trace: _Trace,
        *,
        answer: str,
        citations: list[Citation],
        confidence: ConfidenceLevel,
        fallback: bool,
        grounded: bool,
        incomplete: bool,
        usage: LLMUsage | None,
        flagged: int,
        retrieval_ms: float,
        llm_ms: float,
    ) -> DoneEvent:
        return DoneEvent(
            type="done",
            answer=answer,
            citations=citations,
            confidence=confidence,
            fallback=fallback,
            grounded=grounded,
            incomplete=incomplete,
            usage=usage,
            flagged_chunks=flagged,
            latency_ms=round((time.perf_counter() - trace.started) * 1000, 2),
            retrieval_ms=round(retrieval_ms, 2),
            llm_ms=round(llm_ms, 2),
            model=self.llm.model,
            provider=self.llm.name,
        )
