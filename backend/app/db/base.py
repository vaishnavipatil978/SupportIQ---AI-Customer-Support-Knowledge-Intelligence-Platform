"""Declarative base, naming conventions and shared column mixins.

Naming conventions make constraint names deterministic, so Alembic migrations are
stable across machines and autogenerate does not produce spurious renames.
"""

from datetime import datetime
from typing import ClassVar
from uuid import UUID, uuid4

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    # Fetch server-generated values (created_at, updated_at) with RETURNING on INSERT and
    # UPDATE. Otherwise they are expired after flush, and reading them in async code would
    # need a lazy load, which SQLAlchemy does not allow outside greenlet context.
    __mapper_args__: ClassVar[dict[str, bool]] = {"eager_defaults": True}


class UUIDPrimaryKeyMixin:
    """UUIDs are generated in Python: no round trip to fetch the key, and ids are not
    guessable or sequential, so they are safe to expose in URLs."""

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
