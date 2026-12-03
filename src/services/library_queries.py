"""Read-only queries for the Knowledge Library Dashboard, Document Management, and Benchmarks."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.database.models.library_chunk import LibraryChunk
from src.database.models.library_document import LibraryDocument
from src.schemas.knowledge import BENCHMARK_CATEGORIES


class DashboardStats(BaseModel):
    """Aggregate counts for the Knowledge Library Dashboard."""

    total_documents: int
    approved_production_documents: int
    synthetic_test_documents: int
    tender_test_documents: int
    awaiting_review_documents: int
    indexed_documents: int
    failed_documents: int
    total_indexed_chunks: int


def get_dashboard_stats(session: Session) -> DashboardStats:
    """Compute dashboard KPI counts from library_documents and library_chunks."""
    total_docs = session.scalar(select(func.count(LibraryDocument.id))) or 0
    approved_prod = (
        session.scalar(
            select(func.count(LibraryDocument.id)).where(
                LibraryDocument.data_classification == "production",
                LibraryDocument.approval_status == "approved",
            )
        )
        or 0
    )
    synthetic_docs = (
        session.scalar(
            select(func.count(LibraryDocument.id)).where(
                LibraryDocument.data_classification == "synthetic_test_data"
            )
        )
        or 0
    )
    tender_docs = (
        session.scalar(
            select(func.count(LibraryDocument.id)).where(LibraryDocument.document_type == "tender")
        )
        or 0
    )
    awaiting_review = (
        session.scalar(
            select(func.count(LibraryDocument.id)).where(
                (LibraryDocument.approval_status == "pending_review")
                | (LibraryDocument.ingestion_status == "needs_review")
            )
        )
        or 0
    )
    indexed_docs = (
        session.scalar(
            select(func.count(LibraryDocument.id)).where(
                LibraryDocument.ingestion_status == "indexed"
            )
        )
        or 0
    )
    failed_docs = (
        session.scalar(
            select(func.count(LibraryDocument.id)).where(
                LibraryDocument.ingestion_status == "failed"
            )
        )
        or 0
    )
    total_chunks = (
        session.scalar(
            select(func.count(LibraryChunk.id)).where(LibraryChunk.embedding.is_not(None))
        )
        or 0
    )

    return DashboardStats(
        total_documents=int(total_docs),
        approved_production_documents=int(approved_prod),
        synthetic_test_documents=int(synthetic_docs),
        tender_test_documents=int(tender_docs),
        awaiting_review_documents=int(awaiting_review),
        indexed_documents=int(indexed_docs),
        failed_documents=int(failed_docs),
        total_indexed_chunks=int(total_chunks),
    )


def list_documents(
    session: Session,
    *,
    category: str | None = None,
    classification: str | None = None,
    language: str | None = None,
    ingestion_status: str | None = None,
    approval_status: str | None = None,
    source_type: str | None = None,
    uploaded_after: date | None = None,
    search_text: str | None = None,
    include_benchmarks: bool = False,
    limit: int = 200,
) -> list[LibraryDocument]:
    """Query library documents with optional filters."""
    stmt = select(LibraryDocument)
    if not include_benchmarks:
        stmt = stmt.where(
            LibraryDocument.document_type.notin_(BENCHMARK_CATEGORIES),
            LibraryDocument.data_classification != "benchmark_confidential",
        )
    if category:
        stmt = stmt.where(LibraryDocument.document_type == category)
    if classification:
        stmt = stmt.where(LibraryDocument.data_classification == classification)
    if language:
        stmt = stmt.where(LibraryDocument.language == language)
    if ingestion_status:
        stmt = stmt.where(LibraryDocument.ingestion_status == ingestion_status)
    if approval_status:
        stmt = stmt.where(LibraryDocument.approval_status == approval_status)
    if source_type:
        stmt = stmt.where(LibraryDocument.source_type == source_type)
    if uploaded_after:
        stmt = stmt.where(func.date(LibraryDocument.created_at) >= uploaded_after)
    if search_text and search_text.strip():
        escaped = search_text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            LibraryDocument.title.ilike(pattern, escape="\\")
            | LibraryDocument.original_filename.ilike(pattern, escape="\\")
        )

    stmt = stmt.order_by(LibraryDocument.created_at.desc()).limit(limit)
    return list(session.scalars(stmt).all())


def list_tenders(session: Session) -> list[LibraryDocument]:
    """Return all non-archived tender documents for benchmark association and display."""
    stmt = (
        select(LibraryDocument)
        .where(
            LibraryDocument.document_type == "tender",
            LibraryDocument.approval_status != "archived",
        )
        .order_by(LibraryDocument.created_at.desc())
    )
    return list(session.scalars(stmt).all())


def list_benchmarks(session: Session) -> list[LibraryDocument]:
    """Return confidential benchmark documents (answer keys & tech lead estimates)."""
    stmt = (
        select(LibraryDocument)
        .where(LibraryDocument.document_type.in_(BENCHMARK_CATEGORIES))
        .order_by(LibraryDocument.created_at.desc())
    )
    return list(session.scalars(stmt).all())
