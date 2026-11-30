"""Conversation, message, feedback, usage and ticket persistence, plus analytics queries.
Analytics are aggregated in SQL, so dashboards never load message text into memory."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import (
    Conversation,
    Feedback,
    LLMUsage,
    Message,
    SupportTicket,
)
from app.models.document import Citation, Document
from app.models.enums import FeedbackRating, MessageRole, TicketStatus


class ConversationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, conversation_id: UUID) -> Conversation | None:
        return await self.session.get(Conversation, conversation_id)

    async def list_for_user(self, user_id: UUID, *, limit: int, offset: int) -> tuple[list[Conversation], int]:
        base = select(Conversation).where(Conversation.user_id == user_id)
        total = await self.session.scalar(select(func.count()).select_from(base.subquery()))
        result = await self.session.execute(
            base.order_by(Conversation.updated_at.desc(), Conversation.id).limit(limit).offset(offset)
        )
        return list(result.scalars().all()), int(total or 0)

    async def add(self, conversation: Conversation) -> Conversation:
        self.session.add(conversation)
        await self.session.flush()
        return conversation

    async def delete(self, conversation: Conversation) -> None:
        await self.session.delete(conversation)

    async def recent_messages(self, conversation_id: UUID, limit: int) -> list[Message]:
        result = await self.session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit)
        )
        return list(reversed(result.scalars().all()))

    async def messages_with_details(self, conversation_id: UUID) -> list[Message]:
        from sqlalchemy.orm import selectinload

        result = await self.session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .options(selectinload(Message.feedback), selectinload(Message.usage))
            .order_by(Message.created_at, Message.id)
        )
        return list(result.scalars().all())

    async def add_message(self, message: Message) -> Message:
        self.session.add(message)
        await self.session.flush()
        return message

    async def add_citations(self, citations: Sequence[Citation]) -> None:
        self.session.add_all(citations)
        await self.session.flush()

    async def citations_for_messages(self, message_ids: Sequence[UUID]) -> dict[UUID, list[Citation]]:
        if not message_ids:
            return {}
        result = await self.session.execute(
            select(Citation).where(Citation.message_id.in_(message_ids)).order_by(Citation.number)
        )
        grouped: dict[UUID, list[Citation]] = {}
        for citation in result.scalars().all():
            grouped.setdefault(citation.message_id, []).append(citation)
        return grouped


class FeedbackRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_for_user(self, message_id: UUID, user_id: UUID) -> Feedback | None:
        result = await self.session.execute(
            select(Feedback).where(Feedback.message_id == message_id, Feedback.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def add(self, feedback: Feedback) -> Feedback:
        self.session.add(feedback)
        await self.session.flush()
        return feedback


class UsageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, usage: LLMUsage) -> None:
        self.session.add(usage)
        await self.session.flush()


class TicketRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, ticket_id: UUID) -> SupportTicket | None:
        return await self.session.get(SupportTicket, ticket_id)

    async def list_page(
        self,
        *,
        user_id: UUID | None,
        status: TicketStatus | None,
        limit: int,
        offset: int,
    ) -> tuple[list[SupportTicket], int]:
        conditions = []
        if user_id is not None:
            conditions.append(SupportTicket.user_id == user_id)
        if status is not None:
            conditions.append(SupportTicket.status == status.value)
        base: Select[Any] = select(SupportTicket)
        if conditions:
            base = base.where(and_(*conditions))
        total = await self.session.scalar(select(func.count()).select_from(base.subquery()))
        result = await self.session.execute(
            base.order_by(SupportTicket.created_at.desc(), SupportTicket.id).limit(limit).offset(offset)
        )
        return list(result.scalars().all()), int(total or 0)

    async def add(self, ticket: SupportTicket) -> SupportTicket:
        self.session.add(ticket)
        await self.session.flush()
        return ticket


class AnalyticsRepository:
    """Aggregate queries for the admin dashboard."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def overview(self, since: datetime) -> dict[str, Any]:
        messages = (
            select(
                func.count().label("assistant_messages"),
                func.count(case((Message.fallback.is_(True), 1))).label("unanswered"),
                func.avg(Message.latency_ms).label("avg_latency_ms"),
                func.avg(Message.retrieval_ms).label("avg_retrieval_ms"),
                func.avg(Message.llm_ms).label("avg_llm_ms"),
            )
            .where(Message.role == MessageRole.ASSISTANT.value, Message.created_at >= since)
        )
        row = (await self.session.execute(messages)).one()

        conversations = await self.session.scalar(
            select(func.count()).select_from(Conversation).where(Conversation.created_at >= since)
        )
        tickets = await self.session.scalar(
            select(func.count()).select_from(SupportTicket).where(SupportTicket.created_at >= since)
        )
        feedback = (
            await self.session.execute(
                select(
                    func.count().label("total"),
                    func.count(case((Feedback.rating == FeedbackRating.HELPFUL.value, 1))).label("helpful"),
                    func.count(case((Feedback.rating == FeedbackRating.NOT_HELPFUL.value, 1))).label("not_helpful"),
                ).where(Feedback.created_at >= since)
            )
        ).one()
        usage = (
            await self.session.execute(
                select(
                    func.coalesce(func.sum(LLMUsage.total_tokens), 0),
                    func.coalesce(func.sum(LLMUsage.estimated_cost_usd), 0),
                ).where(LLMUsage.created_at >= since)
            )
        ).one()

        return {
            "conversations": int(conversations or 0),
            "assistant_messages": int(row.assistant_messages or 0),
            "unanswered": int(row.unanswered or 0),
            "avg_latency_ms": float(row.avg_latency_ms or 0),
            "avg_retrieval_ms": float(row.avg_retrieval_ms or 0),
            "avg_llm_ms": float(row.avg_llm_ms or 0),
            "feedback_total": int(feedback.total or 0),
            "feedback_helpful": int(feedback.helpful or 0),
            "feedback_not_helpful": int(feedback.not_helpful or 0),
            "tickets": int(tickets or 0),
            "total_tokens": int(usage[0] or 0),
            "estimated_cost_usd": float(usage[1] or 0),
        }

    async def costs_by_model(self, since: datetime) -> list[dict[str, Any]]:
        result = await self.session.execute(
            select(
                LLMUsage.provider,
                LLMUsage.model,
                func.count().label("requests"),
                func.sum(LLMUsage.input_tokens).label("input_tokens"),
                func.sum(LLMUsage.output_tokens).label("output_tokens"),
                func.sum(LLMUsage.estimated_cost_usd).label("cost"),
                func.avg(LLMUsage.latency_ms).label("avg_latency_ms"),
            )
            .where(LLMUsage.created_at >= since)
            .group_by(LLMUsage.provider, LLMUsage.model)
            .order_by(func.sum(LLMUsage.estimated_cost_usd).desc())
        )
        return [
            {
                "provider": r.provider,
                "model": r.model,
                "requests": int(r.requests),
                "input_tokens": int(r.input_tokens or 0),
                "output_tokens": int(r.output_tokens or 0),
                "estimated_cost_usd": float(r.cost or 0),
                "avg_latency_ms": float(r.avg_latency_ms or 0),
            }
            for r in result.all()
        ]

    async def top_questions(self, since: datetime, limit: int) -> list[dict[str, Any]]:
        normalised = func.lower(func.trim(Message.content))
        result = await self.session.execute(
            select(normalised.label("question"), func.count().label("count"))
            .where(Message.role == MessageRole.USER.value, Message.created_at >= since)
            .group_by(normalised)
            .order_by(func.count().desc(), normalised)
            .limit(limit)
        )
        return [{"question": r.question, "count": int(r.count)} for r in result.all()]

    async def top_documents(self, since: datetime, limit: int) -> list[dict[str, Any]]:
        result = await self.session.execute(
            select(Citation.document_name, Document.id, func.count().label("citations"))
            .join(Message, Message.id == Citation.message_id)
            .outerjoin(Document, Document.id == Citation.document_id)
            .where(Message.created_at >= since)
            .group_by(Citation.document_name, Document.id)
            .order_by(func.count().desc(), Citation.document_name)
            .limit(limit)
        )
        return [
            {"document_name": r.document_name, "document_id": str(r.id) if r.id else None,
             "citations": int(r.citations)}
            for r in result.all()
        ]
