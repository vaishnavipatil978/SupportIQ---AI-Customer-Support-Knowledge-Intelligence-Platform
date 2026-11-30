"""Conversation history, answer feedback, escalation tickets and admin analytics."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import CurrentUser, DbSession, OptionalLLM, require_roles
from app.models.conversation import Feedback, Message, SupportTicket
from app.models.document import Citation
from app.models.enums import FeedbackRating, TicketPriority, TicketStatus, UserRole
from app.models.user import User
from app.schemas.chat import (
    CitationOut,
    ConversationDetail,
    ConversationOut,
    ConversationPage,
    FeedbackOut,
    FeedbackRequest,
    MessageOut,
)
from app.schemas.support import (
    CostsOut,
    OverviewOut,
    TicketCreate,
    TicketOut,
    TicketPage,
    TicketUpdate,
    TopDocumentOut,
    TopQuestionOut,
)
from app.services.support import (
    AnalyticsService,
    ConversationService,
    FeedbackService,
    TicketService,
)

Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
AdminUser = Annotated[User, Depends(require_roles(UserRole.ADMIN))]

# --- conversations ----------------------------------------------------------------

conversations_router = APIRouter(prefix="/conversations", tags=["conversations"])


def _citation_out(c: Citation) -> CitationOut:
    return CitationOut(
        number=c.number,
        document_id=str(c.document_id) if c.document_id else None,
        document_name=c.document_name,
        section_title=c.section_title,
        page_number=c.page_number,
        source_url=c.source_url,
    )


def _message_out(message: Message, citations: list[Citation], my_rating: str | None) -> MessageOut:
    usage = None
    if message.usage is not None:
        usage = {
            "input_tokens": message.usage.input_tokens,
            "output_tokens": message.usage.output_tokens,
            "total_tokens": message.usage.total_tokens,
            "estimated_cost_usd": float(message.usage.estimated_cost_usd),
            "model": message.usage.model,
            "latency_ms": message.usage.latency_ms,
        }
    return MessageOut(
        id=message.id,
        role=message.role,
        content=message.content,
        confidence=message.confidence,
        grounded=message.grounded,
        fallback=message.fallback,
        incomplete=message.incomplete,
        created_at=message.created_at,
        citations=[_citation_out(c) for c in citations],
        my_rating=my_rating,
        usage=usage,
    )


@conversations_router.get("", response_model=ConversationPage, summary="List my conversations")
async def list_conversations(user: CurrentUser, session: DbSession, limit: Limit = 20, offset: Offset = 0) -> ConversationPage:
    items, total = await ConversationService(session).list_mine(user, limit=limit, offset=offset)
    return ConversationPage(items=[ConversationOut.model_validate(c) for c in items], total=total,
                            limit=limit, offset=offset)


@conversations_router.get("/{conversation_id}", response_model=ConversationDetail,
                          summary="Get a conversation with its messages, citations and my ratings")
async def get_conversation(conversation_id: UUID, user: CurrentUser, session: DbSession) -> ConversationDetail:
    service = ConversationService(session)
    conversation, messages = await service.get_for_user(user, conversation_id)
    citations = await service.citations_for([m.id for m in messages])
    detail_messages = [
        _message_out(m, citations.get(m.id, []), _my_rating(m.feedback, user.id)) for m in messages
    ]
    return ConversationDetail(
        id=conversation.id,
        knowledge_base_id=conversation.knowledge_base_id,
        title=conversation.title,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        messages=detail_messages,
    )


@conversations_router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT,
                             summary="Delete a conversation")
async def delete_conversation(conversation_id: UUID, user: CurrentUser, session: DbSession) -> Response:
    await ConversationService(session).delete(user, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _my_rating(feedback: list[Feedback], user_id: UUID) -> str | None:
    for entry in feedback:
        if entry.user_id == user_id:
            return entry.rating
    return None


# --- feedback -------------------------------------------------------------------------

feedback_router = APIRouter(prefix="/feedback", tags=["feedback"])


@feedback_router.post("", response_model=FeedbackOut, summary="Rate an assistant answer (create or update)")
async def submit_feedback(body: FeedbackRequest, user: CurrentUser, session: DbSession) -> FeedbackOut:
    entry = await FeedbackService(session).submit(
        user=user,
        message_id=body.message_id,
        rating=FeedbackRating(body.rating),
        reason=body.reason,
        comment=body.comment,
    )
    return FeedbackOut(
        id=entry.id,
        message_id=entry.message_id,
        rating=entry.rating,
        reason=entry.reason,
        comment=entry.comment,
        created_at=entry.created_at,
    )


# --- tickets -----------------------------------------------------------------------------

tickets_router = APIRouter(prefix="/tickets", tags=["tickets"])


def _ticket_out(ticket: SupportTicket) -> TicketOut:
    return TicketOut.model_validate(ticket)


@tickets_router.post("", status_code=status.HTTP_201_CREATED, response_model=TicketOut,
                     summary="Talk to a human: escalate a conversation to a support ticket")
async def create_ticket(body: TicketCreate, user: CurrentUser, session: DbSession, llm: OptionalLLM) -> TicketOut:
    ticket = await TicketService(session, llm).create(
        user=user,
        conversation_id=body.conversation_id,
        subject=body.subject,
        priority=TicketPriority(body.priority),
    )
    return _ticket_out(ticket)


@tickets_router.get("", response_model=TicketPage, summary="List tickets (customers see their own)")
async def list_tickets(
    user: CurrentUser,
    session: DbSession,
    status_filter: Annotated[TicketStatus | None, Query(alias="status")] = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> TicketPage:
    items, total = await TicketService(session, None).list_for(user, status=status_filter, limit=limit, offset=offset)
    return TicketPage(items=[_ticket_out(t) for t in items], total=total, limit=limit, offset=offset)


@tickets_router.get("/{ticket_id}", response_model=TicketOut, summary="Get a ticket")
async def get_ticket(ticket_id: UUID, user: CurrentUser, session: DbSession) -> TicketOut:
    ticket = await TicketService(session, None).get_for(user, ticket_id)
    return _ticket_out(ticket)


@tickets_router.patch("/{ticket_id}", response_model=TicketOut,
                      summary="Assign, change status or priority (support staff)")
async def update_ticket(ticket_id: UUID, body: TicketUpdate, user: CurrentUser, session: DbSession) -> TicketOut:
    ticket = await TicketService(session, None).update(
        actor=user,
        ticket_id=ticket_id,
        status=body.status,
        assigned_agent_id=body.assigned_agent_id,
        assign_provided="assigned_agent_id" in body.model_fields_set,
        priority=body.priority,
    )
    return _ticket_out(ticket)


# --- analytics -----------------------------------------------------------------------------

analytics_router = APIRouter(prefix="/analytics", tags=["analytics"])
Days = Annotated[int, Query(ge=1, le=365)]


@analytics_router.get("/overview", response_model=OverviewOut, summary="Headline metrics (admin)")
async def analytics_overview(_: AdminUser, session: DbSession, days: Days = 30) -> OverviewOut:
    return OverviewOut(**await AnalyticsService(session).overview(days))


@analytics_router.get("/costs", response_model=CostsOut, summary="AI usage and estimated cost by model (admin)")
async def analytics_costs(_: AdminUser, session: DbSession, days: Days = 30) -> CostsOut:
    return CostsOut(**await AnalyticsService(session).costs(days))


@analytics_router.get("/top-questions", response_model=list[TopQuestionOut],
                      summary="Most frequently asked questions (admin)")
async def analytics_top_questions(_: AdminUser, session: DbSession, days: Days = 30,
                                  limit: Limit = 10) -> list[TopQuestionOut]:
    rows = await AnalyticsService(session).top_questions(days, limit)
    return [TopQuestionOut(**r) for r in rows]


@analytics_router.get("/top-documents", response_model=list[TopDocumentOut],
                      summary="Most frequently cited documents (admin)")
async def analytics_top_documents(_: AdminUser, session: DbSession, days: Days = 30,
                                  limit: Limit = 10) -> list[TopDocumentOut]:
    rows = await AnalyticsService(session).top_documents(days, limit)
    return [TopDocumentOut(**r) for r in rows]
