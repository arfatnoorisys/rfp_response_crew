"""Compliance review persistence, prerequisite validation, and orchestration service."""

from __future__ import annotations

from hashlib import sha256
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.agents.compliance_reviewer import (
    REVIEWER_VERSION,
    run_compliance_reviewer,
)
from src.database.models.compliance_review import ComplianceReviewORM
from src.database.models.run import Run
from src.providers.router import ProviderRouter
from src.schemas.compliance import ComplianceReview
from src.schemas.proposal import ProposalDraft, WriterRequirementInput
from src.services.approval_service import load_approved_run_context
from src.services.estimation_service import load_estimate_result
from src.services.proposal_service import load_proposal_draft
from src.services.retrieval import load_research_result


class ComplianceServiceError(RuntimeError):
    """Base error for Phase 10 Compliance Service operations."""


def compute_review_idempotency_key(
    *,
    run_id: UUID,
    proposal_version: int,
    requirements_version: int,
    correction_cycle: int,
    reviewer_version: str = REVIEWER_VERSION,
) -> str:
    """Build a stable idempotency key bound to run, draft version, requirements, and cycle."""
    raw = (
        f"{run_id}:p{proposal_version}:req{requirements_version}:"
        f"c{correction_cycle}:{reviewer_version}"
    ).encode()
    digest = sha256(raw).hexdigest()[:20]
    return (
        f"review:{reviewer_version}:p{proposal_version}:req{requirements_version}:"
        f"c{correction_cycle}:{digest}"
    )


def get_next_review_version(session: Session, run_id: UUID) -> int:
    """Return the next sequential review_version for a run (1 if none exist)."""
    max_ver = session.scalar(
        select(func.max(ComplianceReviewORM.review_version)).where(
            ComplianceReviewORM.run_id == run_id
        )
    )
    return int(max_ver or 0) + 1


def load_compliance_review(
    session: Session,
    run_id: UUID,
    *,
    version: int | None = None,
) -> ComplianceReview | None:
    """Load the latest (or specific version) ComplianceReview for a run."""
    if version is not None:
        row = session.scalar(
            select(ComplianceReviewORM).where(
                ComplianceReviewORM.run_id == run_id,
                ComplianceReviewORM.review_version == version,
            )
        )
        return ComplianceReview.model_validate(row.review_payload) if row is not None else None

    row = session.scalar(
        select(ComplianceReviewORM)
        .where(ComplianceReviewORM.run_id == run_id)
        .order_by(ComplianceReviewORM.review_version.desc())
        .limit(1)
    )
    if row is not None:
        return ComplianceReview.model_validate(row.review_payload)

    run = session.get(Run, run_id)
    if run is not None and run.compliance_review:
        return ComplianceReview.model_validate(run.compliance_review)
    return None


def list_compliance_reviews(session: Session, run_id: UUID) -> list[ComplianceReview]:
    """Return all persisted ComplianceReview versions for a run, newest first."""
    rows = list(
        session.scalars(
            select(ComplianceReviewORM)
            .where(ComplianceReviewORM.run_id == run_id)
            .order_by(ComplianceReviewORM.review_version.desc())
        ).all()
    )
    return [ComplianceReview.model_validate(r.review_payload) for r in rows]


def save_compliance_review(
    session: Session,
    *,
    run_id: UUID,
    review: ComplianceReview,
) -> ComplianceReview:
    """Persist ComplianceReviewORM and synchronize Run review status fields."""
    run = session.get(Run, run_id)
    if run is None:
        raise ComplianceServiceError(f"Run {run_id} was not found.")

    bound = review.model_copy(update={"run_id": run_id})
    existing = session.scalar(
        select(ComplianceReviewORM).where(
            ComplianceReviewORM.run_id == run_id,
            ComplianceReviewORM.review_version == bound.review_version,
        )
    )
    payload_dict = bound.model_dump(mode="json")
    if not isinstance(existing, ComplianceReviewORM):
        row = ComplianceReviewORM(
            run_id=run_id,
            review_version=bound.review_version,
            proposal_version=bound.proposal_version,
            requirements_version=bound.requirements_version,
            correction_cycle=bound.correction_cycle,
            overall_status=bound.overall_status,
            idempotency_key=bound.idempotency_key,
            review_payload=payload_dict,
        )
        session.add(row)
    else:
        existing.proposal_version = bound.proposal_version
        existing.requirements_version = bound.requirements_version
        existing.correction_cycle = bound.correction_cycle
        existing.overall_status = bound.overall_status
        existing.idempotency_key = bound.idempotency_key
        existing.review_payload = payload_dict

    run.compliance_review = payload_dict
    run.review_status = bound.overall_status
    run.review_cycles = bound.correction_cycle
    run.review_error = None
    session.flush()
    return bound


def review_latest_proposal_draft(
    session: Session,
    *,
    run_id: UUID,
    router: ProviderRouter,
    actor: str | None = None,
    correction_cycle: int = 0,
    expected_proposal_version: int | None = None,
    force_review: bool = False,
    lock_budget_check: bool = True,
) -> tuple[ComplianceReview, bool]:
    """Validate authoritative run inputs, execute Compliance Reviewer, and persist results."""
    session.execute(select(Run.id).where(Run.id == run_id).with_for_update()).scalar_one_or_none()
    run, req_ver, req_rows = load_approved_run_context(session, run_id=run_id, actor=actor)
    draft: ProposalDraft | None = load_proposal_draft(session, run_id)
    if draft is None:
        raise ComplianceServiceError(f"No persisted proposal draft found for run {run_id}.")
    if expected_proposal_version is not None and draft.version != expected_proposal_version:
        raise ComplianceServiceError(
            f"Proposal draft version mismatch: expected v{expected_proposal_version}, "
            f"current is v{draft.version}."
        )

    research = load_research_result(session, run_id)
    if research is None:
        raise ComplianceServiceError(f"Persisted Researcher output is missing for run {run_id}.")
    estimate = load_estimate_result(session, run_id)
    if estimate is None:
        raise ComplianceServiceError(f"Persisted Estimator output is missing for run {run_id}.")

    idemp_key = compute_review_idempotency_key(
        run_id=run_id,
        proposal_version=draft.version,
        requirements_version=req_ver,
        correction_cycle=correction_cycle,
    )
    if not force_review:
        existing = load_compliance_review(session, run_id)
        if (
            existing is not None
            and existing.idempotency_key == idemp_key
            and existing.proposal_version == draft.version
            and existing.requirements_version == req_ver
        ):
            return existing, True

    previous_review = load_compliance_review(session, run_id)
    next_review_ver = get_next_review_version(session, run_id)

    writer_reqs = [
        WriterRequirementInput(
            requirement_id=r.requirement_id,
            text=r.text,
            priority=r.priority,
            category=r.category or "",
            source_page=r.source_page,
            status=r.status,
            notes=r.notes or "",
            clarification_required=bool(r.clarification_required),
        )
        for r in req_rows
    ]
    analysis = run.analysis_result if isinstance(run.analysis_result, dict) else {}
    contradictions = [
        f"{c.get('requirement_id_a', '?')} vs {c.get('requirement_id_b', '?')}: "
        f"{c.get('explanation', '')}"
        for c in (analysis.get("contradictions") or [])
        if isinstance(c, dict)
    ]

    review = run_compliance_reviewer(
        run_id=run_id,
        draft=draft,
        requirements=writer_reqs,
        requirements_version=req_ver,
        research=research,
        estimate=estimate,
        router=router,
        review_version=next_review_ver,
        correction_cycle=correction_cycle,
        contradictions=contradictions,
        previous_review=previous_review,
        idempotency_key=idemp_key,
        session=session,
        lock_budget_check=lock_budget_check,
    )

    persisted = save_compliance_review(session, run_id=run_id, review=review)
    return persisted, False
