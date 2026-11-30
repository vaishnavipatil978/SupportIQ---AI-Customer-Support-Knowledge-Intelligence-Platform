from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.enums import FeedbackRating


class ChatRequest(BaseModel):
    knowledge_base_id: UUID
    conversation_id: UUID | None = None
    message: str = Field(min_length=1, max_length=2000)

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Message cannot be blank")
        return stripped


class CitationOut(BaseModel):
    number: int
    document_id: str | None
    document_name: str
    section_title: str | None
    page_number: int | None
    source_url: str | None


class UsageOut(BaseModel):
    input_tokens: int
    output_tokens: int
    total_tokens: int
    model: str | None
    provider: str | None


class ChatAnswer(BaseModel):
    conversation_id: UUID
    message_id: UUID
    answer: str
    citations: list[CitationOut]
    confidence: str
    fallback: bool
    grounded: bool
    incomplete: bool
    cached: bool
    usage: UsageOut | None
    latency_ms: float | None


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    knowledge_base_id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationPage(BaseModel):
    items: list[ConversationOut]
    total: int
    limit: int
    offset: int


class MessageOut(BaseModel):
    id: UUID
    role: str
    content: str
    confidence: str | None
    grounded: bool
    fallback: bool
    incomplete: bool
    created_at: datetime
    citations: list[CitationOut]
    my_rating: str | None
    usage: dict[str, Any] | None


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class FeedbackRequest(BaseModel):
    message_id: UUID
    rating: FeedbackRating
    reason: str | None = Field(default=None, max_length=64)
    comment: str | None = Field(default=None, max_length=1000)


class FeedbackOut(BaseModel):
    id: UUID
    message_id: UUID
    rating: str
    reason: str | None
    comment: str | None
    created_at: datetime
