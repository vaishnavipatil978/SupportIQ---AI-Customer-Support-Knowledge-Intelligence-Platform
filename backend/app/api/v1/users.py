"""User endpoints: self-service profile and administrator user management."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import CurrentUser, DbSession, require_roles
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.users import (
    ActiveUpdateRequest,
    RoleUpdateRequest,
    UserPage,
    UserResponse,
)
from app.services.users import UserService

router = APIRouter(prefix="/users", tags=["users"])

AdminUser = Annotated[User, Depends(require_roles(UserRole.ADMIN))]


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.get("/me", response_model=UserResponse, summary="Current user profile")
async def read_me(user: CurrentUser) -> UserResponse:
    return UserResponse.model_validate(user)


@router.get("", response_model=UserPage, summary="List users (admin)")
async def list_users(
    admin: AdminUser,
    session: DbSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> UserPage:
    users, total = await UserService(session).list_users(limit=limit, offset=offset)
    return UserPage(
        items=[UserResponse.model_validate(u) for u in users],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.patch("/{user_id}/role", response_model=UserResponse, summary="Change a user's role (admin)")
async def change_role(
    user_id: UUID,
    body: RoleUpdateRequest,
    request: Request,
    admin: AdminUser,
    session: DbSession,
) -> UserResponse:
    user = await UserService(session).change_role(
        actor=admin, target_id=user_id, role=body.role, ip=_client_ip(request)
    )
    return UserResponse.model_validate(user)


@router.patch("/{user_id}/active", response_model=UserResponse, summary="Activate or deactivate a user (admin)")
async def set_active(
    user_id: UUID,
    body: ActiveUpdateRequest,
    request: Request,
    admin: AdminUser,
    session: DbSession,
) -> UserResponse:
    user = await UserService(session).set_active(
        actor=admin, target_id=user_id, active=body.is_active, ip=_client_ip(request)
    )
    return UserResponse.model_validate(user)
