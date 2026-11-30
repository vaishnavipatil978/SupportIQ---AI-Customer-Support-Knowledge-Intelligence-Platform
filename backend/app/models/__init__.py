"""ORM models. Importing this package registers every table on `Base.metadata`,
which Alembic autogenerate and `create_all` rely on."""

from app.models.audit_log import AuditLog
from app.models.conversation import (
    Conversation,
    Feedback,
    LLMUsage,
    Message,
    SupportTicket,
)
from app.models.document import Citation, Document, DocumentChunk
from app.models.enums import (
    DocumentStatus,
    FeedbackRating,
    MessageRole,
    TicketPriority,
    TicketStatus,
    UserRole,
)
from app.models.knowledge_base import KnowledgeBase
from app.models.refresh_token import RefreshToken
from app.models.user import User

__all__ = [
    "AuditLog",
    "Citation",
    "Conversation",
    "Document",
    "DocumentChunk",
    "DocumentStatus",
    "Feedback",
    "FeedbackRating",
    "KnowledgeBase",
    "LLMUsage",
    "Message",
    "MessageRole",
    "RefreshToken",
    "SupportTicket",
    "TicketPriority",
    "TicketStatus",
    "User",
    "UserRole",
]
