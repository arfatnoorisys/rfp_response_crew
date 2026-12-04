"""Idempotent persistence and retrieval for tender requirements and analysis results."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config import Settings
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.schemas.analysis_result import TenderAnalysisResult
from src.schemas.requirement import Requirement
from src.services.auth_service import ADMIN_ROLES, resolve_auth_context


def _apply_requirement_fields(row: RequirementORM, req: Requirement) -> None:
    """Copy validated Requirement schema fields onto a RequirementORM row."""
    row.text = req.text
    row.source_page = req.source_page
    row.source_pages = list(req.source_pages)
    row.source_section = req.source_section
    row.source_excerpt = req.source_excerpt
    row.language = req.language
    row.requirement_type = req.requirement_type.value
    row.confidence = req.confidence
    row.is_explicit = req.is_explicit
    row.clarification_required = req.clarification_required
    row.related_requirement_ids = list(req.related_requirement_ids)
    row.priority = req.priority.value
    row.category = req.category
    row.status = req.status.value
    row.notes = req.notes


def save_analysis_result(
    session: Session,
    *,
    run_id: UUID,
    result: TenderAnalysisResult,
) -> list[RequirementORM]:
    """Persist a validated TenderAnalysisResult and its requirements idempotently for a run."""
    run = session.get(Run, run_id)
    if run is None:
        raise ValueError(f"Run {run_id} does not exist.")

    bound_result = result.model_copy(update={"run_id": run_id})
    run.tender_document_id = bound_result.tender_document_id
    run.language = bound_result.detected_language
    run.analysis_result = bound_result.model_dump(mode="json")

    existing_rows = list(
        session.scalars(select(RequirementORM).where(RequirementORM.run_id == run_id)).all()
    )
    existing_by_req_id = {row.requirement_id: row for row in existing_rows}
    incoming_ids = {req.requirement_id for req in bound_result.requirements}

    # Remove stale rows if re-analyzing with a different requirement ID set.
    for req_id, row in existing_by_req_id.items():
        if req_id not in incoming_ids:
            session.delete(row)

    persisted: list[RequirementORM] = []
    for req in bound_result.requirements:
        target_row = existing_by_req_id.get(req.requirement_id)
        if target_row is None:
            target_row = RequirementORM(run_id=run_id, requirement_id=req.requirement_id)
            session.add(target_row)
        _apply_requirement_fields(target_row, req)
        persisted.append(target_row)

    session.flush()
    return persisted


def get_latest_run_for_tender(
    session: Session,
    tender_id: UUID,
    *,
    created_by: str | None = None,
) -> Run | None:
    """Return the most recent Run associated with a tender document, if any."""
    stmt = select(Run).where(Run.tender_document_id == tender_id)
    if created_by:
        stmt = stmt.where(Run.created_by == created_by)
    stmt = stmt.order_by(Run.created_at.desc()).limit(1)
    return session.scalars(stmt).first()


def list_runs_for_user(
    session: Session,
    *,
    created_by: str | None = None,
    tenant_id: str | None = None,
    tender_document_id: UUID | None = None,
    limit: int = 50,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> list[Run]:
    """Return tender runs ordered newest-first, scoped by RBAC, owner, and tenant."""
    ctx = resolve_auth_context(
        created_by,
        settings=settings,
        oidc_claims=oidc_claims,
        tenant_id=tenant_id,
    )
    is_admin = bool(ctx.roles & ADMIN_ROLES)

    stmt = select(Run)
    if not is_admin:
        if created_by:
            stmt = stmt.where(Run.created_by == created_by)
        if tenant_id:
            stmt = stmt.where(Run.tenant_id == tenant_id)
    elif tenant_id:
        stmt = stmt.where(Run.tenant_id == tenant_id)

    if tender_document_id is not None:
        stmt = stmt.where(Run.tender_document_id == tender_document_id)
    stmt = stmt.order_by(Run.created_at.desc()).limit(limit)
    return list(session.scalars(stmt).all())


def get_run_for_user(
    session: Session,
    run_id: UUID,
    *,
    created_by: str | None = None,
    tenant_id: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> Run | None:
    """Return a single Run if it exists and is authorized for the actor/tenant."""
    run = session.get(Run, run_id)
    if run is None:
        return None
    ctx = resolve_auth_context(
        created_by,
        settings=settings,
        oidc_claims=oidc_claims,
        tenant_id=tenant_id,
    )
    if ctx.roles & ADMIN_ROLES:
        return run
    if tenant_id and run.tenant_id and run.tenant_id != tenant_id:
        return None
    if created_by and run.created_by and run.created_by != created_by:
        return None
    if created_by and not run.created_by:
        return None
    return run


def get_run_requirements(session: Session, run_id: UUID) -> list[RequirementORM]:
    """Return all requirements persisted for a specific run, ordered by page and ID."""
    stmt = (
        select(RequirementORM)
        .where(RequirementORM.run_id == run_id)
        .order_by(
            RequirementORM.source_page.asc().nulls_last(),
            RequirementORM.requirement_id.asc(),
        )
    )
    return list(session.scalars(stmt).all())


def load_analysis_result(session: Session, run_id: UUID) -> TenderAnalysisResult | None:
    """Load and validate the persisted TenderAnalysisResult JSONB for a run, if present."""
    run = session.get(Run, run_id)
    if run is None or not run.analysis_result:
        return None
    return TenderAnalysisResult.model_validate(run.analysis_result)
