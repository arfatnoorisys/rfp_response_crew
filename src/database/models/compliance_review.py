"""ComplianceReview ORM model storing versioned Phase 10 compliance audit results."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from src.database.models.run import Run


class ComplianceReviewORM(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persists each structured ComplianceReview version for an RFP run."""

    __tablename__ = "compliance_reviews"
    __table_args__ = (
        CheckConstraint("review_version >= 1", name="positive_review_version"),
        CheckConstraint("proposal_version >= 1", name="positive_proposal_version"),
        CheckConstraint("requirements_version >= 1", name="positive_requirements_version"),
        CheckConstraint("correction_cycle >= 0 AND correction_cycle <= 2", name="valid_cycle"),
        CheckConstraint(
            "overall_status IN ("
            "'passed', 'passed_with_warnings', 'failed', 'needs_human_decision')",
            name="valid_overall_status",
        ),
        UniqueConstraint("run_id", "review_version", name="uq_compliance_reviews_run_version"),
        Index("ix_compliance_reviews_run_id", "run_id"),
    )

    run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    review_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    proposal_version: Mapped[int] = mapped_column(Integer, nullable=False)
    requirements_version: Mapped[int] = mapped_column(Integer, nullable=False)
    correction_cycle: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    overall_status: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    review_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    run: Mapped[Run] = relationship(back_populates="compliance_reviews")
