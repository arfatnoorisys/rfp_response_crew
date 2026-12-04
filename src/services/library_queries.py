"""Read-only queries for the Knowledge Library Dashboard, Document Management, and Benchmarks."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from src.config import Settings
from src.database.models.library_chunk import LibraryChunk
from src.database.models.library_document import LibraryDocument
from src.schemas.knowledge import BENCHMARK_CATEGORIES
from src.services.auth_service import (
    ADMIN_ROLES,
    BENCHMARK_ROLES,
    AuthorizationError,
    require_role,
    resolve_auth_context,
)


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


def _apply_document_access_filter(
    stmt: Any,
    *,
    actor: str | None = None,
    tenant_id: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> Any:
    """Enforce document ownership, visibility, and tenant isolation on queries."""
    ctx = resolve_auth_context(
        actor,
        settings=settings,
        oidc_claims=oidc_claims,
        tenant_id=tenant_id,
    )
    is_admin = bool(ctx.roles & ADMIN_ROLES)
    if is_admin:
        return stmt

    if ctx.tenant_id:
        stmt = stmt.where(
            or_(
                LibraryDocument.tenant_id.is_(None),
                LibraryDocument.tenant_id == ctx.tenant_id,
            )
        )

    if ctx.actor:
        return stmt.where(
            LibraryDocument.visibility != "quarantined",
            or_(
                LibraryDocument.visibility == "tenant_shared",
                LibraryDocument.created_by == ctx.actor,
            ),
        )
    # Unauthenticated caller (dev only): never expose quarantined or user-owned private docs
    return stmt.where(
        LibraryDocument.visibility != "quarantined",
        or_(
            LibraryDocument.visibility == "tenant_shared",
            LibraryDocument.created_by.is_(None),
        ),
    )


def get_authorized_document(
    session: Session,
    document_id: UUID,
    *,
    actor: str | None = None,
    tenant_id: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> LibraryDocument:
    """Fetch a LibraryDocument while enforcing ownership, visibility, and tenant boundaries."""
    doc = session.get(LibraryDocument, document_id)
    if doc is None:
        raise LookupError(f"Document {document_id} was not found.")

    ctx = resolve_auth_context(
        actor,
        settings=settings,
        oidc_claims=oidc_claims,
        tenant_id=tenant_id,
    )
    if doc.visibility == "benchmark_restricted" or doc.document_type in BENCHMARK_CATEGORIES:
        require_role(
            actor,
            allowed_roles=BENCHMARK_ROLES,
            settings=settings,
            oidc_claims=oidc_claims,
            resource_name=f"benchmark document {document_id}",
        )
        return doc

    if bool(ctx.roles & ADMIN_ROLES):
        return doc

    if doc.visibility == "quarantined":
        raise AuthorizationError(
            f"Document {document_id} is quarantined and requires admin review."
        )

    if doc.tenant_id and ctx.tenant_id and doc.tenant_id != ctx.tenant_id:
        raise AuthorizationError(f"Document {document_id} belongs to a different tenant.")

    if doc.visibility == "tenant_shared":
        return doc

    # Private document: must match owner (in non-dev, unowned private docs are blocked)
    active_env = settings.app_env if settings is not None else "development"
    if not ctx.actor or (doc.created_by and doc.created_by != ctx.actor):
        raise AuthorizationError(f"User is not authorized to access document {document_id}.")
    if doc.created_by is None and active_env != "development":
        raise AuthorizationError(f"Document {document_id} has no assigned owner.")
    return doc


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
    actor: str | None = None,
    tenant_id: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> list[LibraryDocument]:
    """Query library documents with optional filters and ownership/tenant isolation."""
    stmt = select(LibraryDocument)
    if not include_benchmarks:
        stmt = stmt.where(
            LibraryDocument.document_type.notin_(BENCHMARK_CATEGORIES),
            LibraryDocument.data_classification != "benchmark_confidential",
        )
    stmt = _apply_document_access_filter(
        stmt,
        actor=actor,
        tenant_id=tenant_id,
        settings=settings,
        oidc_claims=oidc_claims,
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


def list_tenders(
    session: Session,
    *,
    actor: str | None = None,
    tenant_id: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> list[LibraryDocument]:
    """Return non-archived tender documents visible to the actor/tenant."""
    stmt = (
        select(LibraryDocument)
        .where(
            LibraryDocument.document_type == "tender",
            LibraryDocument.approval_status != "archived",
        )
        .order_by(LibraryDocument.created_at.desc())
    )
    stmt = _apply_document_access_filter(
        stmt,
        actor=actor,
        tenant_id=tenant_id,
        settings=settings,
        oidc_claims=oidc_claims,
    )
    return list(session.scalars(stmt).all())


def list_benchmarks(
    session: Session,
    *,
    actor: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> list[LibraryDocument]:
    """Return confidential benchmark documents (answer keys & tech lead estimates)."""
    require_role(
        actor,
        allowed_roles=BENCHMARK_ROLES,
        settings=settings,
        oidc_claims=oidc_claims,
        resource_name="benchmark management",
    )
    stmt = (
        select(LibraryDocument)
        .where(LibraryDocument.document_type.in_(BENCHMARK_CATEGORIES))
        .order_by(LibraryDocument.created_at.desc())
    )
    return list(session.scalars(stmt).all())
