"""Run ORM model representing each tender processing execution."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from src.database.models.approval import Approval
    from src.database.models.compliance_review import ComplianceReviewORM
    from src.database.models.draft import Draft
    from src.database.models.estimate import Estimate
    from src.database.models.evidence_item import EvidenceItem
    from src.database.models.proposal_approval import ProposalApprovalORM
    from src.database.models.proposal_export import ProposalExportORM
    from src.database.models.requirement import Requirement
    from src.database.models.run_step import RunStep


class Run(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Represents a single tender document processing run."""

    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'awaiting_approval', "
            "'rejected', 'completed', 'failed', 'cancelled')",
            name="valid_status",
        ),
        CheckConstraint("language IN ('en', 'fr')", name="valid_language"),
        CheckConstraint("total_cost_usd >= 0", name="non_negative_cost"),
        CheckConstraint("requirements_version >= 1", name="positive_requirements_version"),
        CheckConstraint(
            "research_status IN ('pending', 'running', 'completed', 'failed', 'retry_required')",
            name="valid_research_status",
        ),
        CheckConstraint(
            "estimation_status IN ('pending', 'running', 'completed', 'failed', 'retry_required')",
            name="valid_estimation_status",
        ),
        CheckConstraint(
            "parallel_execution_status IN ('pending', 'waiting_approval', 'running', "
            "'partial_completed', 'completed', 'failed', 'retry_required')",
            name="valid_parallel_execution_status",
        ),
        CheckConstraint(
            "writer_status IN ('pending', 'running', 'completed', 'failed', 'retry_required')",
            name="valid_writer_status",
        ),
        CheckConstraint(
            "review_status IN ('pending', 'running', 'passed', 'passed_with_warnings', "
            "'failed', 'needs_human_decision', 'retry_required')",
            name="valid_review_status",
        ),
        CheckConstraint("review_cycles >= 0", name="non_negative_review_cycles"),
        Index("ix_runs_created_at", "created_at"),
        Index("ix_runs_status", "status"),
        Index("ix_runs_tender_document_id", "tender_document_id"),
        Index("ix_runs_created_by_tenant", "created_by", "tenant_id"),
        Index("ix_runs_langgraph_thread_id", "langgraph_thread_id", unique=True),
    )

    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tender_document_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("library_documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tenant_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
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
    langgraph_thread_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    langfuse_trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    requirements_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    analysis_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    research_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    estimation_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    parallel_execution_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending"
    )
    research_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    estimation_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    research_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    estimation_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    writer_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    writer_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    proposal_draft: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    review_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    review_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_cycles: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    compliance_review: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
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
    evidence_items: Mapped[list[EvidenceItem]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    estimate: Mapped[Estimate | None] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        uselist=False,
    )
    compliance_reviews: Mapped[list[ComplianceReviewORM]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    proposal_approvals: Mapped[list[ProposalApprovalORM]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    proposal_exports: Mapped[list[ProposalExportORM]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
