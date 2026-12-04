"""Checkpoint 2 human approval, rejection, version binding, and authorization service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from src.database.models.approval import Approval
from src.database.models.proposal_approval import ProposalApprovalORM
from src.database.models.run import Run
from src.observability.langfuse_client import record_checkpoint_event
from src.schemas.compliance import ComplianceReview
from src.schemas.estimate import EstimateResult
from src.schemas.proposal import ProposalDraft
from src.schemas.proposal_approval import ProposalApprovalRecord
from src.services.approval_service import (
    ApprovalConflictError,
    ApprovalRequiredError,
    ApprovalValidationError,
    authorize_run_actor,
)
from src.services.compliance_service import load_compliance_review
from src.services.estimation_service import load_estimate_result
from src.services.proposal_service import load_proposal_draft
from src.services.retrieval import load_research_result

CHECKPOINT_2_TYPE = "final_proposal"
ELIGIBLE_REVIEW_STATUSES = frozenset({"passed", "passed_with_warnings", "needs_human_decision"})


@dataclass(frozen=True, slots=True)
class VerifiedCheckpoint2Context:
    """Authoritative, version-verified context returned across the approval-to-export seam."""

    approval: ProposalApprovalRecord
    run: Run
    draft: ProposalDraft
    review: ComplianceReview
    estimate: EstimateResult | None


def _to_record(row: ProposalApprovalORM) -> ProposalApprovalRecord:
    return ProposalApprovalRecord(
        approval_id=row.id,
        run_id=row.run_id,
        proposal_version=row.proposal_version,
        review_version=row.review_version,
        requirements_version=row.requirements_version,
        research_requirements_version=row.research_requirements_version,
        estimate_requirements_version=row.estimate_requirements_version,
        decision=row.decision,  # type: ignore[arg-type]
        actor=row.actor,
        comments=row.comments,
        decided_at=row.decided_at,
        is_active=row.is_active,
    )


def get_active_proposal_approval(
    session: Session,
    run_id: UUID,
) -> ProposalApprovalRecord | None:
    """Return the latest active Checkpoint 2 approval/rejection record for a run."""
    row = session.scalar(
        select(ProposalApprovalORM)
        .where(
            ProposalApprovalORM.run_id == run_id,
            ProposalApprovalORM.is_active.is_(True),
        )
        .order_by(ProposalApprovalORM.decided_at.desc(), ProposalApprovalORM.created_at.desc())
        .limit(1)
    )
    if not isinstance(row, ProposalApprovalORM):
        return None
    return _to_record(row)


def list_proposal_approvals(session: Session, run_id: UUID) -> list[ProposalApprovalRecord]:
    """Return full Checkpoint 2 approval/rejection audit history, newest first."""
    rows = list(
        session.scalars(
            select(ProposalApprovalORM)
            .where(ProposalApprovalORM.run_id == run_id)
            .order_by(ProposalApprovalORM.decided_at.desc(), ProposalApprovalORM.created_at.desc())
        ).all()
    )
    return [_to_record(r) for r in rows]


def invalidate_proposal_approvals(
    session: Session,
    *,
    run_id: UUID,
    reason: str = "Proposal or authoritative inputs changed.",
) -> None:
    """Invalidate any active Checkpoint 2 approvals when draft or inputs change."""
    session.execute(
        update(ProposalApprovalORM)
        .where(
            ProposalApprovalORM.run_id == run_id,
            ProposalApprovalORM.is_active.is_(True),
        )
        .values(is_active=False)
    )
    existing = session.scalar(
        select(Approval).where(
            Approval.run_id == run_id,
            Approval.checkpoint_type == CHECKPOINT_2_TYPE,
        )
    )
    if existing is not None and existing.status == "approved":
        existing.status = "pending"
        existing.approved_by = None
        existing.approved_at = None
        existing.comments = reason
    session.flush()


def _sync_summary_approval(
    session: Session,
    *,
    run_id: UUID,
    status: str,
    actor: str,
    comments: str | None,
    rejection_reason: str | None,
    requirements_version: int,
    decided_at: datetime,
) -> None:
    existing = session.scalar(
        select(Approval).where(
            Approval.run_id == run_id,
            Approval.checkpoint_type == CHECKPOINT_2_TYPE,
        )
    )
    if existing is None:
        session.add(
            Approval(
                run_id=run_id,
                checkpoint_type=CHECKPOINT_2_TYPE,
                status=status,
                approved_by=actor,
                comments=comments,
                rejection_reason=rejection_reason,
                requirements_version=requirements_version,
                approved_at=decided_at,
            )
        )
    else:
        existing.status = status
        existing.approved_by = actor
        existing.comments = comments
        existing.rejection_reason = rejection_reason
        existing.requirements_version = requirements_version
        existing.approved_at = decided_at


def _load_eligible_draft_and_review(
    session: Session,
    *,
    run_id: UUID,
    expected_proposal_version: int | None = None,
    expected_review_version: int | None = None,
) -> tuple[Run, ProposalDraft, ComplianceReview]:
    run = session.execute(
        select(Run).where(Run.id == run_id).with_for_update()
    ).scalar_one_or_none()
    if run is None:
        raise ApprovalValidationError(f"Run {run_id} was not found.")
    if run.status == "rejected":
        raise ApprovalConflictError(
            f"Run {run_id} was rejected and cannot be approved without a new run."
        )

    draft = load_proposal_draft(session, run_id)
    if draft is None:
        raise ApprovalValidationError(f"No proposal draft found for run {run_id}.")
    if expected_proposal_version is not None and draft.version != expected_proposal_version:
        raise ApprovalConflictError(
            f"Proposal draft changed (expected v{expected_proposal_version}, "
            f"current v{draft.version})."
        )

    review = load_compliance_review(session, run_id)
    if review is None:
        raise ApprovalValidationError(
            f"Proposal draft v{draft.version} has not been reviewed by Compliance Reviewer."
        )
    if review.proposal_version != draft.version:
        raise ApprovalConflictError(
            f"Latest Compliance Review (v{review.review_version}) is for draft "
            f"v{review.proposal_version}, not current draft v{draft.version}."
        )
    if expected_review_version is not None and review.review_version != expected_review_version:
        raise ApprovalConflictError(
            f"Compliance Review changed (expected v{expected_review_version}, "
            f"current v{review.review_version})."
        )
    if review.overall_status not in ELIGIBLE_REVIEW_STATUSES:
        raise ApprovalConflictError(
            f"Review status '{review.overall_status}' is not eligible for Checkpoint 2 approval."
        )

    req_ver = run.requirements_version or 1
    if draft.requirements_version != req_ver or review.requirements_version != req_ver:
        raise ApprovalConflictError(
            "Requirements revision changed after review; re-review required."
        )
    return run, draft, review


def approve_checkpoint_2(
    session: Session,
    *,
    run_id: UUID,
    actor: str,
    comments: str | None = None,
    expected_proposal_version: int | None = None,
    expected_review_version: int | None = None,
    langfuse_client: Any = None,
) -> ProposalApprovalRecord:
    """Record idempotent human approval for Checkpoint 2 bound to exact draft/review revisions."""
    run, draft, review = _load_eligible_draft_and_review(
        session,
        run_id=run_id,
        expected_proposal_version=expected_proposal_version,
        expected_review_version=expected_review_version,
    )
    cleaned_actor = authorize_run_actor(run, actor=actor, require_actor=True)
    req_ver = run.requirements_version or 1

    existing = get_active_proposal_approval(session, run_id)
    if (
        existing is not None
        and existing.is_active
        and existing.decision == "approved"
        and existing.actor == cleaned_actor
        and existing.proposal_version == draft.version
        and existing.review_version == review.review_version
        and existing.requirements_version == req_ver
    ):
        return existing

    # Deactivate prior approvals for older revisions before recording new approval
    invalidate_proposal_approvals(
        session, run_id=run_id, reason="Superseded by new Checkpoint 2 approval."
    )

    now = datetime.now(UTC)
    cleaned_comments = comments.strip() if comments and comments.strip() else None
    row = ProposalApprovalORM(
        run_id=run_id,
        proposal_version=draft.version,
        review_version=review.review_version,
        requirements_version=req_ver,
        research_requirements_version=draft.research_requirements_version,
        estimate_requirements_version=draft.estimate_requirements_version,
        decision="approved",
        actor=cleaned_actor,
        comments=cleaned_comments,
        decided_at=now,
        is_active=True,
    )
    session.add(row)
    _sync_summary_approval(
        session,
        run_id=run_id,
        status="approved",
        actor=cleaned_actor,
        comments=cleaned_comments,
        rejection_reason=None,
        requirements_version=req_ver,
        decided_at=now,
    )
    session.flush()

    record_checkpoint_event(
        langfuse_client,
        run_id=run_id,
        event_name="checkpoint_2_approved",
        user_id=cleaned_actor,
        metadata={
            "checkpoint_type": CHECKPOINT_2_TYPE,
            "approval_decision": "approved",
            "proposal_version": draft.version,
            "review_version": review.review_version,
            "requirements_version": req_ver,
        },
    )
    return _to_record(row)


def reject_checkpoint_2(
    session: Session,
    *,
    run_id: UUID,
    actor: str,
    reason: str,
    langfuse_client: Any = None,
) -> ProposalApprovalRecord:
    """Record Checkpoint 2 human rejection with mandatory reason and block export."""
    run = session.execute(
        select(Run).where(Run.id == run_id).with_for_update()
    ).scalar_one_or_none()
    if run is None:
        raise ApprovalValidationError(f"Run {run_id} was not found.")
    cleaned_actor = authorize_run_actor(run, actor=actor, require_actor=True)
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise ApprovalValidationError("A rejection comment/reason is required.")

    draft = load_proposal_draft(session, run_id)
    review = load_compliance_review(session, run_id)
    p_ver = draft.version if draft else 1
    r_ver = review.review_version if review else 1
    req_ver = run.requirements_version or 1

    invalidate_proposal_approvals(
        session, run_id=run_id, reason="Superseded by Checkpoint 2 rejection."
    )

    now = datetime.now(UTC)
    row = ProposalApprovalORM(
        run_id=run_id,
        proposal_version=p_ver,
        review_version=r_ver,
        requirements_version=req_ver,
        research_requirements_version=draft.research_requirements_version if draft else None,
        estimate_requirements_version=draft.estimate_requirements_version if draft else None,
        decision="rejected",
        actor=cleaned_actor,
        comments=cleaned_reason,
        decided_at=now,
        is_active=True,
    )
    session.add(row)
    _sync_summary_approval(
        session,
        run_id=run_id,
        status="rejected",
        actor=cleaned_actor,
        comments=cleaned_reason,
        rejection_reason=cleaned_reason,
        requirements_version=req_ver,
        decided_at=now,
    )
    run.status = "rejected"
    run.current_step = "checkpoint_2_rejected"
    run.completed_at = now
    session.flush()

    record_checkpoint_event(
        langfuse_client,
        run_id=run_id,
        event_name="checkpoint_2_rejected",
        user_id=cleaned_actor,
        level="WARNING",
        status_message="Checkpoint 2 rejected by human reviewer.",
        metadata={
            "checkpoint_type": CHECKPOINT_2_TYPE,
            "approval_decision": "rejected",
            "proposal_version": p_ver,
            "review_version": r_ver,
            "requirements_version": req_ver,
        },
    )
    return _to_record(row)


def load_verified_checkpoint_2_context(
    session: Session,
    *,
    run_id: UUID,
    actor: str | None = None,
) -> VerifiedCheckpoint2Context:
    """Verify active Checkpoint 2 approval and return all authoritative records in one pass."""
    run = session.get(Run, run_id)
    if run is None:
        raise ApprovalRequiredError(f"Run {run_id} was not found.")
    if run.status == "rejected":
        raise ApprovalRequiredError(f"Run {run_id} was rejected and cannot be exported.")
    authorize_run_actor(run, actor=actor, require_actor=bool(run.created_by))

    approval = get_active_proposal_approval(session, run_id)
    if approval is None or not approval.is_active or approval.decision != "approved":
        raise ApprovalRequiredError(
            f"Run {run_id} does not have an active Checkpoint 2 human approval."
        )

    draft = load_proposal_draft(session, run_id)
    if draft is None:
        raise ApprovalRequiredError(f"Proposal draft is missing for run {run_id}.")
    if approval.proposal_version != draft.version:
        raise ApprovalRequiredError(
            f"Approval is bound to proposal v{approval.proposal_version}, "
            f"but current draft is v{draft.version}."
        )

    review = load_compliance_review(session, run_id)
    if review is None or review.review_version != approval.review_version:
        raise ApprovalRequiredError(
            "Approval does not match the current Compliance Review version."
        )
    if review.overall_status not in ELIGIBLE_REVIEW_STATUSES:
        raise ApprovalRequiredError(
            f"Compliance Review status '{review.overall_status}' is not eligible for export."
        )

    req_ver = run.requirements_version or 1
    if approval.requirements_version != req_ver or draft.requirements_version != req_ver:
        raise ApprovalRequiredError(
            "Approved requirements revision changed after Checkpoint 2 approval."
        )

    research = load_research_result(session, run_id)
    estimate = load_estimate_result(session, run_id)
    if research is not None and approval.research_requirements_version is not None:
        if research.requirements_version != approval.research_requirements_version:
            raise ApprovalRequiredError("Researcher revision changed after Checkpoint 2 approval.")
    if estimate is not None and approval.estimate_requirements_version is not None:
        if estimate.requirements_version != approval.estimate_requirements_version:
            raise ApprovalRequiredError("Estimator revision changed after Checkpoint 2 approval.")

    return VerifiedCheckpoint2Context(
        approval=approval,
        run=run,
        draft=draft,
        review=review,
        estimate=estimate,
    )


def verify_checkpoint_2_approval(
    session: Session,
    *,
    run_id: UUID,
    actor: str | None = None,
) -> ProposalApprovalRecord:
    """Authoritative backend guard verifying active Checkpoint 2 approval matches all revisions."""
    return load_verified_checkpoint_2_context(session, run_id=run_id, actor=actor).approval
