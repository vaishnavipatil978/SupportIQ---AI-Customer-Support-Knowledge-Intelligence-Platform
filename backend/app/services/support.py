"""Conversation history, feedback, escalation tickets and analytics."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, BadRequestError, ForbiddenError, NotFoundError
from app.llm.base import LLMProvider
from app.models.conversation import Conversation, Feedback, Message, SupportTicket
from app.models.enums import (
    FeedbackRating,
    MessageRole,
    TicketPriority,
    TicketStatus,
    UserRole,
)
from app.models.user import User
from app.rag.prompts import ChatMessage
from app.repositories.audit import AuditRepository
from app.repositories.conversations import (
    AnalyticsRepository,
    ConversationRepository,
    FeedbackRepository,
    TicketRepository,
)
from app.repositories.users import UserRepository

logger = logging.getLogger("app.support")

STAFF_ROLES = frozenset({UserRole.SUPPORT_AGENT.value, UserRole.ADMIN.value})

# Allowed status transitions. Anything not listed is refused with a conflict.
TICKET_TRANSITIONS: dict[TicketStatus, frozenset[TicketStatus]] = {
    TicketStatus.OPEN: frozenset({TicketStatus.ASSIGNED, TicketStatus.CLOSED}),
    TicketStatus.ASSIGNED: frozenset({TicketStatus.IN_PROGRESS, TicketStatus.OPEN, TicketStatus.CLOSED}),
    TicketStatus.IN_PROGRESS: frozenset({TicketStatus.RESOLVED, TicketStatus.ASSIGNED}),
    TicketStatus.RESOLVED: frozenset({TicketStatus.CLOSED, TicketStatus.IN_PROGRESS}),
    TicketStatus.CLOSED: frozenset(),
}


class ConversationService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.conversations = ConversationRepository(session)

    async def list_mine(self, user: User, *, limit: int, offset: int) -> tuple[list[Conversation], int]:
        return await self.conversations.list_for_user(user.id, limit=limit, offset=offset)

    async def get_for_user(self, user: User, conversation_id: UUID) -> tuple[Conversation, list[Message]]:
        conversation = await self._owned(user, conversation_id)
        messages = await self.conversations.messages_with_details(conversation.id)
        return conversation, messages

    async def delete(self, user: User, conversation_id: UUID) -> None:
        conversation = await self._owned(user, conversation_id)
        await self.conversations.delete(conversation)
        await self.session.commit()

    async def citations_for(self, message_ids: list[UUID]) -> dict[UUID, list[Any]]:
        return await self.conversations.citations_for_messages(message_ids)

    async def _owned(self, user: User, conversation_id: UUID) -> Conversation:
        conversation = await self.conversations.get(conversation_id)
        if conversation is None or (conversation.user_id != user.id and user.role != UserRole.ADMIN.value):
            raise NotFoundError("Conversation not found")
        return conversation


class FeedbackService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.feedback = FeedbackRepository(session)
        self.conversations = ConversationRepository(session)

    async def submit(
        self,
        *,
        user: User,
        message_id: UUID,
        rating: FeedbackRating,
        reason: str | None,
        comment: str | None,
    ) -> Feedback:
        message = await self.session.get(Message, message_id)
        if message is None:
            raise NotFoundError("Message not found")
        conversation = await self.conversations.get(message.conversation_id)
        if conversation is None or conversation.user_id != user.id:
            raise NotFoundError("Message not found")
        if message.role != MessageRole.ASSISTANT.value:
            raise BadRequestError("Only assistant answers can be rated", code="FEEDBACK_NOT_RATABLE")
        if rating is FeedbackRating.HELPFUL and (reason or comment):
            raise BadRequestError("Reasons and comments are only accepted for 'not_helpful' ratings",
                                  code="FEEDBACK_INVALID")

        existing = await self.feedback.get_for_user(message_id, user.id)
        if existing is not None:
            existing.rating = rating.value
            existing.reason = reason
            existing.comment = comment
            await self.session.commit()
            return existing
        entry = await self.feedback.add(
            Feedback(message_id=message_id, user_id=user.id, rating=rating.value, reason=reason, comment=comment)
        )
        await self.session.commit()
        return entry


async def build_ticket_summary(llm: LLMProvider | None, transcript: list[ChatMessage], fallback: str) -> str:
    """A short summary for the human agent. If the model is unavailable the deterministic
    fallback is used and the reason is logged, so the ticket can still be created."""
    if llm is None or not transcript:
        return fallback
    prompt = [
        ChatMessage(
            role="system",
            content=(
                "Summarise the customer support conversation for a human agent in at most three sentences. "
                "Use only facts that appear in the transcript. Do not add advice or policy statements."
            ),
        ),
        ChatMessage(
            role="user",
            content="<transcript>\n" + "\n".join(f"{m.role}: {m.content}" for m in transcript) + "\n</transcript>",
        ),
    ]
    pieces: list[str] = []
    try:
        async for chunk in llm.stream(prompt, temperature=0.0, max_output_tokens=200):
            if chunk.text:
                pieces.append(chunk.text)
    except AppError as exc:
        logger.warning("ticket summary fell back to transcript excerpt",
                       extra={"fields": {"error_code": exc.code}})
        return fallback
    text = "".join(pieces).strip()
    return text[:2000] or fallback


class TicketService:
    def __init__(self, session: AsyncSession, llm: LLMProvider | None) -> None:
        self.session = session
        self.llm = llm
        self.tickets = TicketRepository(session)
        self.conversations = ConversationRepository(session)
        self.audit = AuditRepository(session)
        self.users = UserRepository(session)

    async def create(
        self,
        *,
        user: User,
        conversation_id: UUID,
        subject: str | None,
        priority: TicketPriority,
    ) -> SupportTicket:
        conversation = await self.conversations.get(conversation_id)
        if conversation is None or conversation.user_id != user.id:
            raise NotFoundError("Conversation not found")
        messages = await self.conversations.recent_messages(conversation.id, limit=20)
        if not messages:
            raise BadRequestError("Ask a question before contacting a human", code="TICKET_EMPTY_CONVERSATION")

        last_user = next((m for m in reversed(messages) if m.role == MessageRole.USER.value), None)
        last_answer = next((m for m in reversed(messages) if m.role == MessageRole.ASSISTANT.value), None)
        fallback = (
            f"Customer asked: {last_user.content[:300]}" if last_user else "Customer requested human support."
        )
        if last_answer is not None:
            fallback += f" Last AI answer confidence: {last_answer.confidence or 'unknown'}."
        transcript = [ChatMessage(role=m.role, content=m.content[:1000]) for m in messages]
        summary = await build_ticket_summary(self.llm, transcript, fallback)

        ticket = await self.tickets.add(
            SupportTicket(
                conversation_id=conversation.id,
                user_id=user.id,
                subject=(subject or (last_user.content if last_user else "Support request"))[:200],
                priority=priority.value,
                status=TicketStatus.OPEN.value,
                summary=summary,
                ai_context={
                    "knowledge_base_id": str(conversation.knowledge_base_id),
                    "message_count": len(messages),
                    "last_confidence": last_answer.confidence if last_answer else None,
                    "last_fallback": bool(last_answer.fallback) if last_answer else None,
                },
            )
        )
        await self.audit.record("ticket.created", actor_id=user.id, target_type="ticket", target_id=str(ticket.id))
        await self.session.commit()
        return ticket

    async def list_for(self, user: User, *, status: TicketStatus | None, limit: int, offset: int) -> tuple[list[SupportTicket], int]:
        owner = None if user.role in STAFF_ROLES else user.id
        return await self.tickets.list_page(user_id=owner, status=status, limit=limit, offset=offset)

    async def get_for(self, user: User, ticket_id: UUID) -> SupportTicket:
        ticket = await self.tickets.get(ticket_id)
        if ticket is None:
            raise NotFoundError("Ticket not found")
        if user.role not in STAFF_ROLES and ticket.user_id != user.id:
            raise NotFoundError("Ticket not found")
        return ticket

    async def update(
        self,
        *,
        actor: User,
        ticket_id: UUID,
        status: TicketStatus | None,
        assigned_agent_id: UUID | None,
        assign_provided: bool,
        priority: TicketPriority | None,
    ) -> SupportTicket:
        if actor.role not in STAFF_ROLES:
            raise ForbiddenError()
        ticket = await self.get_for(actor, ticket_id)

        if assign_provided:
            if assigned_agent_id is None:
                ticket.assigned_agent_id = None
                if ticket.status == TicketStatus.ASSIGNED.value:
                    ticket.status = TicketStatus.OPEN.value
            else:
                agent = await self.users.get_by_id(assigned_agent_id)
                if agent is None or agent.role not in STAFF_ROLES or not agent.is_active:
                    raise BadRequestError("Assignee must be an active support agent or admin",
                                          code="INVALID_ASSIGNEE")
                ticket.assigned_agent_id = agent.id
                if ticket.status == TicketStatus.OPEN.value:
                    ticket.status = TicketStatus.ASSIGNED.value

        if status is not None:
            current = TicketStatus(ticket.status)
            if status is not current:
                if status not in TICKET_TRANSITIONS[current]:
                    raise BadRequestError(f"Cannot move a ticket from {current} to {status}",
                                          code="INVALID_TRANSITION")
                if status in {TicketStatus.ASSIGNED, TicketStatus.IN_PROGRESS} and ticket.assigned_agent_id is None:
                    raise BadRequestError("Assign the ticket before moving it forward", code="TICKET_UNASSIGNED")
                ticket.status = status.value

        if priority is not None:
            ticket.priority = priority.value

        await self.audit.record("ticket.updated", actor_id=actor.id, target_type="ticket", target_id=str(ticket.id),
                                details={"status": ticket.status, "priority": ticket.priority})
        await self.session.commit()
        return ticket


class AnalyticsService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = AnalyticsRepository(session)

    @staticmethod
    def _since(days: int) -> datetime:
        return datetime.now(UTC) - timedelta(days=days)

    async def overview(self, days: int) -> dict[str, Any]:
        since = self._since(days)
        data = await self.repo.overview(since)
        answered = data["assistant_messages"] - data["unanswered"]
        total_feedback = data["feedback_total"]
        data.update(
            {
                "days": days,
                "questions_answered": answered,
                "positive_feedback_pct": _pct(data["feedback_helpful"], total_feedback),
                "negative_feedback_pct": _pct(data["feedback_not_helpful"], total_feedback),
                "escalation_rate_pct": _pct(data["tickets"], data["conversations"]),
            }
        )
        return data

    async def costs(self, days: int) -> dict[str, Any]:
        rows = await self.repo.costs_by_model(self._since(days))
        return {"days": days, "by_model": rows,
                "total_estimated_cost_usd": round(sum(r["estimated_cost_usd"] for r in rows), 6)}

    async def top_questions(self, days: int, limit: int) -> list[dict[str, Any]]:
        return await self.repo.top_questions(self._since(days), limit)

    async def top_documents(self, days: int, limit: int) -> list[dict[str, Any]]:
        return await self.repo.top_documents(self._since(days), limit)


def _pct(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 2) if whole else 0.0
