"""Draft ORM model storing versioned proposal sections."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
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


class Draft(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Stores a versioned proposal section generated for a run."""

    __tablename__ = "drafts"
    __table_args__ = (
        CheckConstraint("version >= 1", name="positive_version"),
        CheckConstraint("language IN ('en', 'fr')", name="valid_language"),
        CheckConstraint(
            "status IN ('draft', 'reviewed', 'approved', 'superseded')",
            name="valid_status",
        ),
        UniqueConstraint("run_id", "section", "version", name="run_section_version"),
        Index("ix_drafts_run_id_section", "run_id", "section"),
    )

    run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    section: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="en")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    section_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    run: Mapped[Run] = relationship(back_populates="drafts")
