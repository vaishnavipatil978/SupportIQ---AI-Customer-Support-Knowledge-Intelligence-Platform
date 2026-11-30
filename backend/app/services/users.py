"""Administrative user management. Every change is audited."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenError, NotFoundError
from app.models.enums import UserRole
from app.models.user import User
from app.repositories.audit import AuditRepository
from app.repositories.refresh_tokens import RefreshTokenRepository
from app.repositories.users import UserRepository


class UserService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.tokens = RefreshTokenRepository(session)
        self.audit = AuditRepository(session)

    async def list_users(self, *, limit: int, offset: int) -> tuple[list[User], int]:
        return await self.users.list_page(limit=limit, offset=offset)

    async def get_user(self, user_id: UUID) -> User:
        user = await self.users.get_by_id(user_id)
        if user is None:
            raise NotFoundError("User not found")
        return user

    async def change_role(self, *, actor: User, target_id: UUID, role: UserRole, ip: str | None) -> User:
        if actor.id == target_id:
            raise ForbiddenError("You cannot change your own role")
        target = await self.get_user(target_id)
        previous = target.role
        target.role = role.value
        await self.audit.record(
            "user.role_changed",
            actor_id=actor.id,
            target_type="user",
            target_id=str(target.id),
            details={"from": previous, "to": role.value},
            ip_address=ip,
        )
        await self.session.commit()
        return target

    async def set_active(self, *, actor: User, target_id: UUID, active: bool, ip: str | None) -> User:
        if actor.id == target_id and not active:
            raise ForbiddenError("You cannot deactivate your own account")
        target = await self.get_user(target_id)
        target.is_active = active
        if not active:
            # Deactivation ends every session immediately.
            await self.tokens.revoke_all_for_user(target.id, datetime.now(UTC))
        await self.audit.record(
            "user.activation_changed",
            actor_id=actor.id,
            target_type="user",
            target_id=str(target.id),
            details={"active": active},
            ip_address=ip,
        )
        await self.session.commit()
        return target
