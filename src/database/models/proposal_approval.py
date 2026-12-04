"""ProposalApproval ORM model storing version-bound Checkpoint 2 human decisions."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from src.database.models.run import Run


class ProposalApprovalORM(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Records every Checkpoint 2 approval or rejection bound to exact draft/review revisions."""

    __tablename__ = "proposal_approvals"
    __table_args__ = (
        CheckConstraint("proposal_version >= 1", name="positive_proposal_version"),
        CheckConstraint("review_version >= 1", name="positive_review_version"),
        CheckConstraint("requirements_version >= 1", name="positive_requirements_version"),
        CheckConstraint("decision IN ('approved', 'rejected')", name="valid_decision"),
        Index("ix_proposal_approvals_run_id", "run_id"),
    )

    run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    proposal_version: Mapped[int] = mapped_column(Integer, nullable=False)
    review_version: Mapped[int] = mapped_column(Integer, nullable=False)
    requirements_version: Mapped[int] = mapped_column(Integer, nullable=False)
    research_requirements_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimate_requirements_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    comments: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    run: Mapped[Run] = relationship(back_populates="proposal_approvals")
