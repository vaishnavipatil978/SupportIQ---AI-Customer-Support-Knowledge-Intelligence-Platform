from fastapi import APIRouter

from app.api.v1 import auth, chat, knowledge, support, users

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(knowledge.router)
api_router.include_router(chat.router)
api_router.include_router(support.conversations_router)
api_router.include_router(support.feedback_router)
api_router.include_router(support.tickets_router)
api_router.include_router(support.analytics_router)
