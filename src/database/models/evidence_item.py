"""EvidenceItem ORM model storing verified Researcher evidence linked to sources."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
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


class EvidenceItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persists a verifiable evidence item retrieved by the Researcher agent."""

    __tablename__ = "evidence_items"
    __table_args__ = (
        CheckConstraint("original_language IN ('en', 'fr')", name="valid_original_language"),
        CheckConstraint(
            "verification_status IN ('directly_supported', 'partially_relevant', "
            "'contextual', 'no_matching_evidence')",
            name="valid_verification_status",
        ),
        CheckConstraint("relevance_score >= 0 AND relevance_score <= 1", name="valid_relevance"),
        CheckConstraint("requirements_version >= 1", name="positive_requirements_version"),
        UniqueConstraint("run_id", "evidence_id", name="run_evidence_id"),
        Index("ix_evidence_items_run_id", "run_id"),
        Index("ix_evidence_items_source_document_id", "source_document_id"),
    )

    run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    evidence_id: Mapped[str] = mapped_column(String(64), nullable=False)
    requirements_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    related_requirement_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    source_document_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("library_documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_chunk_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("library_chunks.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_document_title: Mapped[str] = mapped_column(String(512), nullable=False)
    source_document_type: Mapped[str] = mapped_column(String(32), nullable=False)
    data_classification: Mapped[str] = mapped_column(
        String(32), nullable=False, default="production"
    )
    original_language: Mapped[str] = mapped_column(String(8), nullable=False, default="en")
    exact_excerpt: Mapped[str] = mapped_column(Text, nullable=False)
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_heading: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_location: Mapped[str] = mapped_column(String(255), nullable=False)
    proposal_section: Mapped[str | None] = mapped_column(String(128), nullable=True)
    relevance_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    retrieval_method: Mapped[str] = mapped_column(
        String(64), nullable=False, default="pgvector_cosine"
    )
    supporting_explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    verification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="contextual"
    )

    run: Mapped[Run] = relationship(back_populates="evidence_items")
