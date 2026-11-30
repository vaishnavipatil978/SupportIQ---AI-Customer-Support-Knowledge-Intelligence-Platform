"""Chat endpoints: server-sent event streaming and a single-response variant.

The streaming endpoint opens its own database session rather than using the request
dependency. Request-scoped sessions can be closed before a long stream finishes, and the
stream must be able to persist the answer whenever it ends.
"""

from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.api.deps import AppSettings, DbSession, Runtime, UserRateLimited
from app.schemas.chat import ChatAnswer, ChatRequest
from app.services.chat import ChatService
from app.utils.sse import format_event

router = APIRouter(prefix="/chat", tags=["chat"])


def _answer_model(payload: dict[str, Any]) -> ChatAnswer:
    return ChatAnswer.model_validate(payload)


@router.post(
    "/stream",
    summary="Ask a question; the answer streams as server-sent events",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {}}, "description": "Events: conversation, retrieval, token, error, done"},
        404: {"description": "Knowledge base or conversation not found"},
        503: {"description": "AI assistant not configured or provider unavailable"},
    },
)
async def chat_stream(
    body: ChatRequest,
    request: Request,
    user: UserRateLimited,
    runtime: Runtime,
    settings: AppSettings,
) -> StreamingResponse:
    factory = request.app.state.session_factory

    # Validate access before the response starts, so errors get real HTTP status codes.
    async with factory() as check_session:
        await ChatService(check_session, settings, runtime).check_access(
            user=user, knowledge_base_id=body.knowledge_base_id, conversation_id=body.conversation_id
        )

    async def events() -> AsyncIterator[str]:
        async with factory() as session:
            service = ChatService(session, settings, runtime)
            async for name, payload in service.stream(
                user=user,
                knowledge_base_id=body.knowledge_base_id,
                question=body.message,
                conversation_id=body.conversation_id,
            ):
                yield format_event(name, payload)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("", response_model=ChatAnswer, summary="Ask a question and receive the full answer")
async def chat(
    body: ChatRequest,
    user: UserRateLimited,
    session: DbSession,
    runtime: Runtime,
    settings: AppSettings,
) -> ChatAnswer:
    payload = await ChatService(session, settings, runtime).answer_once(
        user=user,
        knowledge_base_id=body.knowledge_base_id,
        question=body.message,
        conversation_id=body.conversation_id,
    )
    return _answer_model(payload)
