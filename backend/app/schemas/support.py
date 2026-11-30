from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import TicketPriority, TicketStatus


class TicketCreate(BaseModel):
    conversation_id: UUID
    subject: str | None = Field(default=None, max_length=200)
    priority: TicketPriority = TicketPriority.MEDIUM


class TicketUpdate(BaseModel):
    """Fields left out are unchanged. `assigned_agent_id: null` explicitly unassigns."""

    status: TicketStatus | None = None
    assigned_agent_id: UUID | None = None
    priority: TicketPriority | None = None


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID | None
    user_id: UUID
    assigned_agent_id: UUID | None
    subject: str
    priority: TicketPriority
    status: TicketStatus
    summary: str
    ai_context: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class TicketPage(BaseModel):
    items: list[TicketOut]
    total: int
    limit: int
    offset: int


class OverviewOut(BaseModel):
    days: int
    conversations: int
    assistant_messages: int
    questions_answered: int
    unanswered: int
    avg_latency_ms: float
    avg_retrieval_ms: float
    avg_llm_ms: float
    feedback_total: int
    feedback_helpful: int
    feedback_not_helpful: int
    positive_feedback_pct: float
    negative_feedback_pct: float
    tickets: int
    escalation_rate_pct: float
    total_tokens: int
    estimated_cost_usd: float


class CostsOut(BaseModel):
    days: int
    by_model: list[dict[str, Any]]
    total_estimated_cost_usd: float


class TopQuestionOut(BaseModel):
    question: str
    count: int


class TopDocumentOut(BaseModel):
    document_name: str
    document_id: str | None
    citations: int
