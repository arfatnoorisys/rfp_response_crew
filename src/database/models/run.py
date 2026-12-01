"""Run ORM model representing each tender processing execution."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, Index, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from src.database.models.approval import Approval
    from src.database.models.draft import Draft
    from src.database.models.requirement import Requirement
    from src.database.models.run_step import RunStep


class Run(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Represents a single tender document processing run."""

    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'awaiting_approval', "
            "'completed', 'failed', 'cancelled')",
            name="valid_status",
        ),
        CheckConstraint("language IN ('en', 'fr')", name="valid_language"),
        CheckConstraint("total_cost_usd >= 0", name="non_negative_cost"),
        Index("ix_runs_created_at", "created_at"),
        Index("ix_runs_status", "status"),
    )

    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="en")
    tender_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    tender_storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    total_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 6),
        nullable=False,
        default=Decimal("0"),
    )
    current_step: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    steps: Mapped[list[RunStep]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    requirements: Mapped[list[Requirement]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    drafts: Mapped[list[Draft]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    approvals: Mapped[list[Approval]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
