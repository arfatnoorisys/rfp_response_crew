"""LibraryDocument ORM model for historical proposals and case studies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from src.database.models.library_chunk import LibraryChunk


class LibraryDocument(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Stores metadata for an approved historical proposal or case study."""

    __tablename__ = "library_documents"
    __table_args__ = (
        CheckConstraint("document_type IN ('proposal', 'case_study')", name="valid_document_type"),
        CheckConstraint("language IN ('en', 'fr')", name="valid_language"),
        CheckConstraint(
            "ingestion_status IN ('pending', 'processing', 'indexed', 'failed')",
            name="valid_ingestion_status",
        ),
        Index("ix_library_documents_type_language", "document_type", "language"),
    )

    title: Mapped[str] = mapped_column(String(512), nullable=False)
    document_type: Mapped[str] = mapped_column(String(32), nullable=False)
    language: Mapped[str] = mapped_column(String(8), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    file_format: Mapped[str] = mapped_column(String(16), nullable=False)
    # Named doc_metadata in Python to avoid shadowing DeclarativeBase.metadata.
    doc_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
    )
    ingestion_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")

    chunks: Mapped[list[LibraryChunk]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
