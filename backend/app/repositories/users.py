"""User persistence. Queries are built with the ORM, so every value is a bound parameter."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, user_id: UUID) -> User | None:
        return await self.session.get(User, user_id)

    async def get_by_email(self, email: str) -> User | None:
        result = await self.session.execute(select(User).where(User.email == email))
        return result.scalar_one_or_none()

    async def list_page(self, *, limit: int, offset: int) -> tuple[list[User], int]:
        total = await self.session.scalar(select(func.count()).select_from(User))
        result = await self.session.execute(
            select(User).order_by(User.created_at, User.id).limit(limit).offset(offset)
        )
        return list(result.scalars().all()), int(total or 0)

    async def add(self, user: User) -> User:
        self.session.add(user)
        await self.session.flush()
        return user

    async def record_failed_login(self, user: User, *, max_attempts: int, locked_until: datetime) -> None:
        """Count a failed attempt. When the limit is reached the account is locked and the
        counter resets, so the lock is the only state that persists."""
        user.failed_login_count += 1
        if user.failed_login_count >= max_attempts:
            user.locked_until = locked_until
            user.failed_login_count = 0

    @staticmethod
    def reset_login_failures(user: User) -> None:
        user.failed_login_count = 0
        user.locked_until = None
