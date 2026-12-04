"""LibraryDocument ORM model for tenders, knowledge library, and benchmark documents."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from src.database.models.library_chunk import LibraryChunk


class LibraryDocument(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Stores metadata and processing state for uploaded documents."""

    __tablename__ = "library_documents"
    __table_args__ = (
        CheckConstraint(
            "document_type IN ('tender', 'proposal', 'case_study', "
            "'answer_key', 'tech_lead_estimate', 'supporting_document')",
            name="valid_document_type",
        ),
        CheckConstraint(
            "data_classification IN ('production', 'synthetic_test_data', "
            "'tender_test_data', 'benchmark_confidential')",
            name="valid_data_classification",
        ),
        CheckConstraint(
            "approval_status IN ('pending_review', 'approved', 'rejected', 'archived')",
            name="valid_approval_status",
        ),
        CheckConstraint("language IN ('en', 'fr')", name="valid_language"),
        CheckConstraint(
            "ingestion_status IN ('pending', 'uploaded', 'validating', 'extracting', "
            "'needs_review', 'chunking', 'embedding', 'processing', 'indexed', "
            "'failed', 'archived')",
            name="valid_ingestion_status",
        ),
        CheckConstraint("version >= 1", name="positive_version"),
        CheckConstraint(
            "visibility IN ('private', 'tenant_shared', 'benchmark_restricted', 'quarantined')",
            name="valid_visibility",
        ),
        Index("ix_library_documents_type_language", "document_type", "language"),
        Index(
            "ix_library_documents_classification_status",
            "data_classification",
            "approval_status",
            "ingestion_status",
        ),
        Index("ix_library_documents_associated_tender", "associated_tender_id"),
        Index("ix_library_documents_owner_tenant", "created_by", "tenant_id"),
        Index("ix_library_documents_visibility", "visibility"),
    )

    title: Mapped[str] = mapped_column(String(512), nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tenant_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    visibility: Mapped[str] = mapped_column(String(32), nullable=False, default="private")
    document_type: Mapped[str] = mapped_column(String(32), nullable=False)
    data_classification: Mapped[str] = mapped_column(
        String(32), nullable=False, default="production"
    )
    approval_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending_review"
    )
    language: Mapped[str] = mapped_column(String(8), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    file_format: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_latest: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    parent_document_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("library_documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    associated_tender_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("library_documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    client_or_project_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    industry: Mapped[str | None] = mapped_column(String(128), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Named doc_metadata in Python to avoid shadowing DeclarativeBase.metadata.
    doc_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
    )
    extraction_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )
    processing_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    ingestion_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")

    chunks: Mapped[list[LibraryChunk]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
