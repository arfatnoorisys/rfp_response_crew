"""ProposalExport ORM model storing controlled DOCX export metadata and idempotency."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from src.database.models.run import Run


class ProposalExportORM(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Tracks versioned DOCX exports authorized by a specific ProposalApproval."""

    __tablename__ = "proposal_exports"
    __table_args__ = (
        CheckConstraint("proposal_version >= 1", name="positive_proposal_version"),
        CheckConstraint("review_version >= 1", name="positive_review_version"),
        CheckConstraint("template_version >= 1", name="positive_template_version"),
        CheckConstraint("file_size_bytes >= 0", name="non_negative_file_size"),
        CheckConstraint("language IN ('en', 'fr')", name="valid_language"),
        CheckConstraint(
            "export_status IN ('pending', 'completed', 'failed')",
            name="valid_export_status",
        ),
        UniqueConstraint("run_id", "idempotency_key", name="uq_proposal_exports_run_idemp"),
        Index("ix_proposal_exports_run_id", "run_id"),
    )

    run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    approval_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("proposal_approvals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    proposal_version: Mapped[int] = mapped_column(Integer, nullable=False)
    review_version: Mapped[int] = mapped_column(Integer, nullable=False)
    template_version: Mapped[int] = mapped_column(Integer, nullable=False)
    template_name: Mapped[str] = mapped_column(String(255), nullable=False)
    language: Mapped[str] = mapped_column(String(8), nullable=False)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    export_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    exported_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    exported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    run: Mapped[Run] = relationship(back_populates="proposal_exports")
