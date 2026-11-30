"""Chat orchestration: conversation resolution, cache, RAG pipeline and persistence.

`stream` yields (event_name, payload) pairs. The HTTP layer decides how to frame them,
which keeps this service testable without any HTTP machinery.

Persistence rules:
  * The user's question is stored before generation starts.
  * A completed answer is stored with its citations, flags, timings and usage.
  * If the client disconnects or the stream fails part-way, the partial answer is still
    stored, marked incomplete, so support staff can see what the customer received.
"""

import logging
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.llm.pricing import estimate_cost_usd
from app.models.conversation import Conversation, LLMUsage, Message
from app.models.document import Citation
from app.models.enums import MessageRole
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User
from app.rag.grounding import ConfidenceLevel
from app.rag.pipeline import (
    DoneEvent,
    ErrorEvent,
    PipelineConfig,
    RAGPipeline,
    RetrievalEvent,
    TokenEvent,
)
from app.rag.prompts import ChatMessage
from app.rag.retrieval import Retriever
from app.repositories.conversations import ConversationRepository, UsageRepository
from app.repositories.knowledge import KnowledgeBaseRepository
from app.services.runtime import RagRuntime

logger = logging.getLogger("app.chat")

TITLE_LENGTH = 80


class ChatService:
    def __init__(self, session: AsyncSession, settings: Settings, runtime: RagRuntime) -> None:
        self.session = session
        self.settings = settings
        self.runtime = runtime
        self.conversations = ConversationRepository(session)
        self.usage = UsageRepository(session)
        self.kbs = KnowledgeBaseRepository(session)

    # --- public entry points --------------------------------------------------

    async def stream(
        self,
        *,
        user: User,
        knowledge_base_id: UUID,
        question: str,
        conversation_id: UUID | None,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        kb = await self._knowledge_base(knowledge_base_id)
        conversation = await self._resolve_conversation(user, kb, question, conversation_id)
        history = await self._history(conversation.id)

        question_message = await self.conversations.add_message(
            Message(conversation_id=conversation.id, role=MessageRole.USER.value, content=question)
        )
        await self.session.commit()
        yield "conversation", {"conversation_id": str(conversation.id), "message_id": str(question_message.id)}

        cache = self.runtime.cache
        cache_key = cache.key(kb.id, kb.version, question) if cache and not history else None
        if cache is not None and cache_key is not None:
            cached = await cache.get(cache_key)
            if cached is not None:
                async for event in self._serve_cached(conversation, cached):
                    yield event
                return

        pipeline = self._pipeline(kb)
        pipeline_events = pipeline.answer(kb.id, question, history)
        partial_tokens: list[str] = []
        done: DoneEvent | None = None
        try:
            async for event in pipeline_events:
                if isinstance(event, RetrievalEvent):
                    yield "retrieval", {
                        "confidence": event.confidence.value,
                        "score": event.score,
                        "source_count": event.source_count,
                    }
                elif isinstance(event, TokenEvent):
                    partial_tokens.append(event.text)
                    yield "token", {"text": event.text}
                elif isinstance(event, ErrorEvent):
                    yield "error", {"code": event.code, "message": event.message}
                elif isinstance(event, DoneEvent):
                    done = event
        finally:
            await pipeline_events.aclose()
            if done is None:
                # Disconnect or failure: keep what the customer actually received.
                await self._store_partial(conversation, "".join(partial_tokens))

        if done is None:
            return

        message = await self._store_completed(conversation, done)
        if cache is not None and cache_key is not None and self._cacheable(done):
            await cache.put(cache_key, self._cache_payload(done, kb.version))
        yield "done", self._done_payload(conversation, message, done, cached=False)

    async def check_access(self, *, user: User, knowledge_base_id: UUID, conversation_id: UUID | None) -> None:
        """Raise the same errors `stream` would, without writing anything. Used to reject a
        request before the streaming response has started."""
        kb = await self._knowledge_base(knowledge_base_id)
        if conversation_id is not None:
            await self._resolve_conversation(user, kb, "", conversation_id)

    async def answer_once(
        self, *, user: User, knowledge_base_id: UUID, question: str, conversation_id: UUID | None
    ) -> dict[str, Any]:
        final: dict[str, Any] | None = None
        async for name, payload in self.stream(
            user=user, knowledge_base_id=knowledge_base_id, question=question, conversation_id=conversation_id
        ):
            if name == "done":
                final = payload
        if final is None:
            raise BadRequestError("The answer could not be completed", code="ANSWER_INCOMPLETE")
        return final

    # --- resolution helpers -----------------------------------------------------

    async def _knowledge_base(self, kb_id: UUID) -> KnowledgeBase:
        kb = await self.kbs.get(kb_id)
        if kb is None:
            raise NotFoundError("Knowledge base not found")
        return kb

    async def _resolve_conversation(
        self, user: User, kb: KnowledgeBase, question: str, conversation_id: UUID | None
    ) -> Conversation:
        if conversation_id is None:
            title = " ".join(question.split())[:TITLE_LENGTH] or "New conversation"
            conversation = Conversation(user_id=user.id, knowledge_base_id=kb.id, title=title)
            await self.conversations.add(conversation)
            return conversation

        conversation = await self.conversations.get(conversation_id)
        # Same error for "missing" and "someone else's": ids must not reveal existence.
        if conversation is None or conversation.user_id != user.id:
            raise NotFoundError("Conversation not found")
        if conversation.knowledge_base_id != kb.id:
            raise BadRequestError("This conversation belongs to a different knowledge base",
                                  code="CONVERSATION_KB_MISMATCH")
        return conversation

    async def _history(self, conversation_id: UUID) -> list[ChatMessage]:
        recent = await self.conversations.recent_messages(conversation_id, limit=self.settings.history_limit_messages)
        return [ChatMessage(role=m.role, content=m.content) for m in recent if m.role in ("user", "assistant")]

    def _pipeline(self, kb: KnowledgeBase) -> RAGPipeline:
        retriever = Retriever(
            self.runtime.embeddings,
            self.runtime.vector_store_factory(self.session),
            top_k=self.settings.top_k,
            similarity_threshold=self.settings.similarity_threshold,
            rerank_top_k=self.settings.rerank_top_k,
        )
        config = PipelineConfig(
            confidence_threshold=self.settings.confidence_threshold,
            max_context_tokens=self.settings.max_context_tokens,
            history_max_turns=self.settings.history_limit_messages // 2,
        )
        return RAGPipeline(retriever=retriever, llm=self.runtime.llm, config=config)

    # --- cache -----------------------------------------------------------------

    @staticmethod
    def _cacheable(done: DoneEvent) -> bool:
        return (
            done.confidence is ConfidenceLevel.HIGH
            and done.grounded
            and not done.fallback
            and not done.incomplete
        )

    @staticmethod
    def _cache_payload(done: DoneEvent, kb_version: int) -> dict[str, Any]:
        return {
            "answer": done.answer,
            "confidence": done.confidence.value,
            "kb_version": kb_version,
            "citations": [_citation_dict(c) for c in done.citations],
        }

    async def _serve_cached(self, conversation: Conversation, cached: dict[str, Any]) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        citations = cached.get("citations", [])
        yield "retrieval", {"confidence": cached["confidence"], "score": None, "source_count": len(citations),
                             "cached": True}
        yield "token", {"text": cached["answer"]}
        message = Message(
            conversation_id=conversation.id,
            role=MessageRole.ASSISTANT.value,
            content=cached["answer"],
            confidence=cached["confidence"],
            grounded=True,
            fallback=False,
            incomplete=False,
            flagged_chunks=0,
        )
        await self.conversations.add_message(message)
        await self.conversations.add_citations(
            [_citation_row(message.id, c) for c in citations]
        )
        conversation.updated_at = func.now()
        await self.session.commit()
        payload = {
            "conversation_id": str(conversation.id),
            "message_id": str(message.id),
            "answer": cached["answer"],
            "citations": citations,
            "confidence": cached["confidence"],
            "fallback": False,
            "grounded": True,
            "incomplete": False,
            "cached": True,
            "usage": None,
            "latency_ms": None,
        }
        yield "done", payload

    # --- persistence -----------------------------------------------------------

    async def _store_completed(self, conversation: Conversation, done: DoneEvent) -> Message:
        message = await self.conversations.add_message(
            Message(
                conversation_id=conversation.id,
                role=MessageRole.ASSISTANT.value,
                content=done.answer,
                confidence=done.confidence.value,
                grounded=done.grounded,
                fallback=done.fallback,
                incomplete=done.incomplete,
                retrieval_ms=done.retrieval_ms,
                llm_ms=done.llm_ms,
                latency_ms=done.latency_ms,
                flagged_chunks=done.flagged_chunks,
            )
        )
        if done.citations:
            await self.conversations.add_citations(
                [_citation_row(message.id, _citation_dict(c), chunk_id=c.chunk_id) for c in done.citations]
            )
        if done.usage is not None and done.model and done.provider:
            cost = estimate_cost_usd(done.usage, self.settings.llm_input_price_per_1m,
                                     self.settings.llm_output_price_per_1m)
            await self.usage.add(
                LLMUsage(
                    message_id=message.id,
                    provider=done.provider,
                    model=done.model,
                    input_tokens=done.usage.input_tokens,
                    output_tokens=done.usage.output_tokens,
                    total_tokens=done.usage.total_tokens,
                    estimated_cost_usd=cost,
                    latency_ms=done.llm_ms,
                )
            )
        conversation.updated_at = func.now()
        await self.session.commit()
        return message

    async def _store_partial(self, conversation: Conversation, text: str) -> None:
        try:
            await self.conversations.add_message(
                Message(
                    conversation_id=conversation.id,
                    role=MessageRole.ASSISTANT.value,
                    content=text,
                    incomplete=True,
                    grounded=False,
                    fallback=False,
                )
            )
            conversation.updated_at = func.now()
            await self.session.commit()
        except Exception:
            # The original failure is what the caller needs to see; log this one in full.
            await self.session.rollback()
            logger.exception("could not store partial answer", extra={"fields": {"conversation_id": str(conversation.id)}})

    def _done_payload(self, conversation: Conversation, message: Message, done: DoneEvent, *, cached: bool) -> dict[str, Any]:
        usage = None
        if done.usage is not None:
            usage = {
                "input_tokens": done.usage.input_tokens,
                "output_tokens": done.usage.output_tokens,
                "total_tokens": done.usage.total_tokens,
                "model": done.model,
                "provider": done.provider,
            }
        return {
            "conversation_id": str(conversation.id),
            "message_id": str(message.id),
            "answer": done.answer,
            "citations": [_citation_dict(c) for c in done.citations],
            "confidence": done.confidence.value,
            "fallback": done.fallback,
            "grounded": done.grounded,
            "incomplete": done.incomplete,
            "cached": cached,
            "usage": usage,
            "latency_ms": done.latency_ms,
        }


def _citation_dict(citation: Any) -> dict[str, Any]:
    return {
        "number": citation.number,
        "document_id": str(citation.document_id) if citation.document_id else None,
        "document_name": citation.document_name,
        "section_title": citation.section_title,
        "page_number": citation.page_number,
        "source_url": citation.source_url,
    }


def _citation_row(message_id: UUID, data: dict[str, Any], chunk_id: UUID | None = None) -> Citation:
    document_id = data.get("document_id")
    return Citation(
        message_id=message_id,
        number=data["number"],
        document_id=UUID(document_id) if document_id else None,
        chunk_id=chunk_id,
        document_name=data["document_name"],
        section_title=data.get("section_title"),
        page_number=data.get("page_number"),
        source_url=data.get("source_url"),
        details={},
    )


