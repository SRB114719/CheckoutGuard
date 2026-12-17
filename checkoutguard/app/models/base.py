"""SQLAlchemy declarative base, naming conventions, and shared model helpers."""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, MetaData
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.types import UTCDateTime

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Shared declarative base for all CheckoutGuard ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """UTC creation and update timestamps."""

    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


def enum_check(
    column_name: str,
    enum_cls: type[StrEnum],
    constraint_name: str | None = None,
) -> CheckConstraint:
    """Build a SQLite/PostgreSQL-compatible VARCHAR enum CHECK constraint."""
    allowed = ", ".join(f"'{member.value}'" for member in enum_cls)
    return CheckConstraint(
        f"{column_name} IN ({allowed})",
        name=constraint_name or f"{column_name}_enum",
    )
