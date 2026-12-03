"""Requirement ORM model storing extracted Must and Should compliance items."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from src.database.models.run import Run


class Requirement(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Stores an extracted tender requirement and its compliance status."""

    __tablename__ = "requirements"
    __table_args__ = (
        CheckConstraint(
            "priority IN ('must', 'should', 'informational', 'Must', 'Should')",
            name="valid_priority",
        ),
        CheckConstraint(
            "status IN ('pending', 'met', 'partly_met', 'not_met', 'needs_clarification', "
            "'Met', 'Partly Met', 'Not Met', 'Needs Clarification')",
            name="valid_status",
        ),
        CheckConstraint(
            "source_page IS NULL OR source_page >= 1",
            name="positive_source_page",
        ),
        UniqueConstraint("run_id", "requirement_id", name="run_requirement_id"),
        Index("ix_requirements_run_priority_status", "run_id", "priority", "status"),
    )

    run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    requirement_id: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    source_page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_pages: Mapped[list[int]] = mapped_column(JSONB, nullable=False, default=list)
    source_section: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str | None] = mapped_column(String(8), nullable=True)
    requirement_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_explicit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    clarification_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    related_requirement_ids: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
    )
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    category: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    run: Mapped[Run] = relationship(back_populates="requirements")
