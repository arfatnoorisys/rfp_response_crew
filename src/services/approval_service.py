"""Approval, requirement editing, revisioning, and authorization service for Checkpoint 1."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config import Settings
from src.database.models.approval import Approval
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.observability.langfuse_client import record_checkpoint_event
from src.schemas.requirement import RequirementPriority
from src.services.auth_service import ADMIN_ROLES, resolve_auth_context

CHECKPOINT_1_TYPE = "compliance_matrix"


class ApprovalError(RuntimeError):
    """Base error for Checkpoint 1 approval and editing workflows."""


class ApprovalAuthorizationError(ApprovalError):
    """Raised when an actor is missing or unauthorized to access/approve a run."""


class ApprovalValidationError(ApprovalError):
    """Raised when requirement edits or approval inputs fail validation."""


class ApprovalConflictError(ApprovalError):
    """Raised on stale requirements_version or invalid state transitions (e.g. rejected run)."""


class ApprovalRequiredError(ApprovalError):
    """Raised when downstream execution is attempted without a valid Checkpoint 1 approval."""


class RequirementEdit(BaseModel):
    """Validated human edit payload for a single requirement (source_page is immutable)."""

    requirement_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1)
    priority: RequirementPriority
    category: str = Field(min_length=1, max_length=128)
    notes: str = Field(default="")

    @field_validator("text", "category", mode="before")
    @classmethod
    def _strip_required(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Field must be a non-empty string.")
        return value.strip()

    @field_validator("notes", mode="before")
    @classmethod
    def _strip_notes(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()


def authorize_run_actor(
    run: Run,
    *,
    actor: str | None,
    require_actor: bool = True,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
    tenant_id: str | None = None,
    allow_admin: bool = True,
) -> str:
    """Verify that actor is authenticated (when required) and authorized for this run."""
    cleaned = (actor or "").strip()
    if require_actor and not cleaned:
        raise ApprovalAuthorizationError("An authenticated user identity is required.")

    ctx = resolve_auth_context(
        cleaned or None,
        settings=settings,
        oidc_claims=oidc_claims,
        tenant_id=tenant_id,
    )
    is_admin = allow_admin and bool(ctx.roles & ADMIN_ROLES)

    if ctx.tenant_id and run.tenant_id and run.tenant_id != ctx.tenant_id and not is_admin:
        raise ApprovalAuthorizationError(
            f"User '{cleaned}' is not authorized to access run {run.id} across tenants."
        )

    if run.created_by:
        if not cleaned:
            raise ApprovalAuthorizationError(
                f"Run {run.id} requires authenticated owner '{run.created_by}'."
            )
        if run.created_by != cleaned and not is_admin:
            raise ApprovalAuthorizationError(
                f"User '{cleaned}' is not authorized to modify or approve run {run.id}."
            )
    elif require_actor and settings is not None and settings.is_production and not is_admin:
        raise ApprovalAuthorizationError(
            f"Unowned run {run.id} requires administrator authorization in production."
        )
    return cleaned


def get_checkpoint_1_approval(session: Session, run_id: UUID) -> Approval | None:
    """Return the Checkpoint 1 (compliance_matrix) Approval row for a run, if any."""
    stmt = select(Approval).where(
        Approval.run_id == run_id,
        Approval.checkpoint_type == CHECKPOINT_1_TYPE,
    )
    return session.execute(stmt).scalar_one_or_none()


def update_run_requirements(
    session: Session,
    *,
    run_id: UUID,
    edits: list[RequirementEdit],
    actor: str | None = None,
) -> tuple[int, bool]:
    """Persist validated requirement edits, bump version, and invalidate stale approvals.

    Source page references (`source_page`, `source_pages`) are never modified by this function.
    Returns `(current_requirements_version, changed)`.
    """
    run = session.execute(
        select(Run).where(Run.id == run_id).with_for_update()
    ).scalar_one_or_none()
    if run is None:
        raise ApprovalValidationError(f"Run {run_id} was not found.")
    authorize_run_actor(run, actor=actor, require_actor=True)

    if run.status == "rejected":
        raise ApprovalConflictError(
            f"Run {run_id} is rejected and its requirements cannot be edited."
        )
    if run.status == "completed" and run.current_step == "checkpoint_1_approved":
        raise ApprovalConflictError(
            f"Run {run_id} is already approved and settled at Checkpoint 1; "
            "start a new run to modify requirements."
        )
    if not edits:
        return (run.requirements_version or 1), False

    rows = list(
        session.scalars(select(RequirementORM).where(RequirementORM.run_id == run_id)).all()
    )
    by_id = {row.requirement_id: row for row in rows}

    seen_ids: set[str] = set()
    for edit in edits:
        if edit.requirement_id in seen_ids:
            raise ApprovalValidationError(
                f"Duplicate requirement_id '{edit.requirement_id}' in edit batch."
            )
        seen_ids.add(edit.requirement_id)
        if edit.requirement_id not in by_id:
            raise ApprovalValidationError(
                f"Requirement '{edit.requirement_id}' does not belong to run {run_id}."
            )

    changed = False
    for edit in edits:
        row = by_id[edit.requirement_id]
        new_priority = edit.priority.value
        new_notes = edit.notes or None
        if (
            row.text != edit.text
            or row.priority != new_priority
            or (row.category or "") != edit.category
            or (row.notes or None) != new_notes
        ):
            row.text = edit.text
            row.priority = new_priority
            row.category = edit.category
            row.notes = new_notes
            changed = True

    if not changed:
        return (run.requirements_version or 1), False

    run.requirements_version = (run.requirements_version or 1) + 1

    # Keep JSONB analysis_result synchronized if present.
    if isinstance(run.analysis_result, dict) and isinstance(
        run.analysis_result.get("requirements"), list
    ):
        updated_reqs = []
        edit_map = {e.requirement_id: e for e in edits}
        for item in run.analysis_result["requirements"]:
            if isinstance(item, dict) and item.get("requirement_id") in edit_map:
                e = edit_map[item["requirement_id"]]
                item = {
                    **item,
                    "text": e.text,
                    "priority": e.priority.value,
                    "category": e.category,
                    "notes": e.notes,
                }
            updated_reqs.append(item)
        run.analysis_result = {**run.analysis_result, "requirements": updated_reqs}

    # Editing requirements after an earlier approval invalidates that approval.
    existing_approval = get_checkpoint_1_approval(session, run_id)
    if existing_approval is not None and existing_approval.status == "approved":
        existing_approval.status = "pending"
        existing_approval.approved_by = None
        existing_approval.approved_at = None
        existing_approval.requirements_version = None
        existing_approval.comments = (
            f"Approval invalidated after requirements edit (v{run.requirements_version})."
        )
        if run.status == "completed" and run.current_step == "checkpoint_1_approved":
            run.status = "awaiting_approval"
            run.current_step = "checkpoint_1_pending"

    session.flush()
    return run.requirements_version, True


def revise_approved_requirements(
    session: Session,
    *,
    run_id: UUID,
    edits: list[RequirementEdit],
    actor: str | None,
    confirm_invalidation: bool = False,
) -> tuple[int, bool]:
    """Create a new matrix revision after Checkpoint 1 approval and invalidate downstream state.

    Preserves previous ProposalDraft, ComplianceReview, ProposalApproval, and ProposalExport
    history rows while clearing active downstream execution flags so the run resumes from
    Checkpoint 1.
    """
    if not confirm_invalidation:
        raise ApprovalValidationError(
            "Explicit confirmation is required to revise an approved requirements matrix."
        )
    new_ver, changed = update_run_requirements(
        session,
        run_id=run_id,
        edits=edits,
        actor=actor,
    )
    if not changed:
        return new_ver, False

    run = session.execute(
        select(Run).where(Run.id == run_id).with_for_update()
    ).scalar_one_or_none()
    if run is None:
        raise ApprovalValidationError(f"Run {run_id} was not found.")

    # Reset active run execution state back to Checkpoint 1 pending; historical table rows remain.
    run.status = "awaiting_approval"
    run.current_step = "checkpoint_1_pending"
    run.completed_at = None
    run.research_status = "pending"
    run.research_result = None
    run.research_error = None
    run.estimation_status = "pending"
    run.estimation_result = None
    run.estimation_error = None
    run.parallel_execution_status = "pending"
    run.writer_status = "pending"
    run.proposal_draft = None
    run.writer_error = None
    run.review_status = "pending"
    run.compliance_review = None
    run.review_error = None
    run.review_cycles = 0

    existing_approval = get_checkpoint_1_approval(session, run_id)
    if existing_approval is not None:
        existing_approval.status = "pending"
        existing_approval.approved_by = None
        existing_approval.approved_at = None
        existing_approval.requirements_version = None
        existing_approval.comments = (
            f"Matrix revised to v{new_ver} by {actor or 'reviewer'}; re-approval required."
        )

    from src.services.proposal_approval_service import invalidate_proposal_approvals

    invalidate_proposal_approvals(
        session,
        run_id=run_id,
        reason=f"Requirements matrix revised to v{new_ver}; downstream approvals invalidated.",
    )
    session.flush()
    return new_ver, True


def _upsert_checkpoint_1_approval(
    session: Session,
    *,
    run_id: UUID,
    existing: Approval | None,
    status: str,
    actor: str,
    comments: str | None,
    rejection_reason: str | None,
    requirements_version: int,
    approved_at: datetime,
) -> Approval:
    if existing is None:
        approval = Approval(
            run_id=run_id,
            checkpoint_type=CHECKPOINT_1_TYPE,
            status=status,
            approved_by=actor,
            comments=comments,
            rejection_reason=rejection_reason,
            requirements_version=requirements_version,
            approved_at=approved_at,
        )
        session.add(approval)
        return approval

    existing.status = status
    existing.approved_by = actor
    existing.comments = comments
    existing.rejection_reason = rejection_reason
    existing.requirements_version = requirements_version
    existing.approved_at = approved_at
    return existing


def approve_checkpoint_1(
    session: Session,
    *,
    run_id: UUID,
    actor: str,
    comments: str | None = None,
    expected_version: int | None = None,
    langfuse_client: Any = None,
) -> Approval:
    """Record idempotent human approval for Checkpoint 1 bound to current requirements_version."""
    run = session.execute(
        select(Run).where(Run.id == run_id).with_for_update()
    ).scalar_one_or_none()
    if run is None:
        raise ApprovalValidationError(f"Run {run_id} was not found.")

    cleaned_actor = authorize_run_actor(run, actor=actor, require_actor=True)

    if run.status == "rejected":
        raise ApprovalConflictError(
            f"Run {run_id} was rejected and cannot be approved without a new run."
        )

    current_version = run.requirements_version or 1
    if expected_version is not None and expected_version != current_version:
        raise ApprovalConflictError(
            f"Requirements changed (expected v{expected_version}, current v{current_version}). "
            "Review the latest version before approving."
        )

    reqs = list(
        session.scalars(select(RequirementORM).where(RequirementORM.run_id == run_id)).all()
    )
    if not reqs:
        raise ApprovalValidationError(f"Run {run_id} has no extracted requirements to approve.")
    for req in reqs:
        if not req.text or not req.text.strip():
            raise ApprovalValidationError(
                f"Requirement '{req.requirement_id}' has an empty description."
            )

    existing = get_checkpoint_1_approval(session, run_id)
    if (
        existing is not None
        and existing.status == "approved"
        and existing.requirements_version == current_version
        and existing.approved_by == cleaned_actor
    ):
        return existing

    now = datetime.now(UTC)
    cleaned_comments = comments.strip() if comments and comments.strip() else None
    approval = _upsert_checkpoint_1_approval(
        session,
        run_id=run_id,
        existing=existing,
        status="approved",
        actor=cleaned_actor,
        comments=cleaned_comments,
        rejection_reason=None,
        requirements_version=current_version,
        approved_at=now,
    )

    session.flush()

    record_checkpoint_event(
        langfuse_client,
        run_id=run_id,
        event_name="checkpoint_1_approved",
        user_id=cleaned_actor,
        metadata={
            "checkpoint_type": CHECKPOINT_1_TYPE,
            "decision": "approved",
            "requirements_version": current_version,
            "requirement_count": len(reqs),
        },
    )
    return approval


def reject_checkpoint_1(
    session: Session,
    *,
    run_id: UUID,
    actor: str,
    reason: str,
    langfuse_client: Any = None,
) -> Approval:
    """Record human rejection for Checkpoint 1 and transition the run to rejected."""
    run = session.execute(
        select(Run).where(Run.id == run_id).with_for_update()
    ).scalar_one_or_none()
    if run is None:
        raise ApprovalValidationError(f"Run {run_id} was not found.")

    cleaned_actor = authorize_run_actor(run, actor=actor, require_actor=True)
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise ApprovalValidationError("A rejection reason is required.")

    current_version = run.requirements_version or 1
    now = datetime.now(UTC)
    existing = get_checkpoint_1_approval(session, run_id)
    approval = _upsert_checkpoint_1_approval(
        session,
        run_id=run_id,
        existing=existing,
        status="rejected",
        actor=cleaned_actor,
        comments=cleaned_reason,
        rejection_reason=cleaned_reason,
        requirements_version=current_version,
        approved_at=now,
    )

    run.status = "rejected"
    run.current_step = "checkpoint_1_rejected"
    run.completed_at = now
    session.flush()

    record_checkpoint_event(
        langfuse_client,
        run_id=run_id,
        event_name="checkpoint_1_rejected",
        user_id=cleaned_actor,
        level="WARNING",
        status_message="Checkpoint 1 rejected by human reviewer.",
        metadata={
            "checkpoint_type": CHECKPOINT_1_TYPE,
            "decision": "rejected",
            "requirements_version": current_version,
        },
    )
    return approval


def verify_checkpoint_1_approval(
    session: Session,
    *,
    run_id: UUID,
    actor: str | None = None,
) -> Approval:
    """Authoritative backend guard blocking downstream execution without valid approval."""
    run = session.get(Run, run_id)
    if run is None:
        raise ApprovalRequiredError(f"Run {run_id} was not found.")
    if run.status == "rejected":
        raise ApprovalRequiredError(f"Run {run_id} was rejected at Checkpoint 1.")
    if actor is not None or run.created_by is not None:
        authorize_run_actor(run, actor=actor, require_actor=False)

    approval = get_checkpoint_1_approval(session, run_id)
    if approval is None or approval.status != "approved":
        raise ApprovalRequiredError(f"Run {run_id} does not have an approved Checkpoint 1 record.")
    if approval.run_id != run_id:
        raise ApprovalRequiredError("Approval record does not belong to this run.")
    current_version = run.requirements_version or 1
    if approval.requirements_version != current_version:
        raise ApprovalRequiredError(
            f"Approval is bound to requirements v{approval.requirements_version}, "
            f"but current requirements are v{current_version}."
        )
    return approval


def load_approved_run_context(
    session: Session,
    *,
    run_id: UUID,
    expected_requirements_version: int | None = None,
    actor: str | None = None,
) -> tuple[Run, int, list[RequirementORM]]:
    """Verify Checkpoint 1 approval, version alignment, and return (run, version, requirements)."""
    approval = verify_checkpoint_1_approval(session, run_id=run_id, actor=actor)
    run = session.get(Run, run_id)
    if run is None:
        raise ApprovalRequiredError(f"Run {run_id} was not found.")
    current_version = run.requirements_version or 1
    if (
        expected_requirements_version is not None
        and expected_requirements_version != current_version
    ):
        raise ApprovalConflictError(
            f"Requirements version mismatch: expected v{expected_requirements_version}, "
            f"current is v{current_version}."
        )
    if approval.requirements_version != current_version:
        raise ApprovalConflictError(
            f"Approval version v{approval.requirements_version} does not match "
            f"current requirements v{current_version}."
        )
    requirements = list(
        session.scalars(
            select(RequirementORM)
            .where(RequirementORM.run_id == run_id)
            .order_by(RequirementORM.requirement_id.asc())
        ).all()
    )
    if not requirements:
        raise ApprovalValidationError(f"Run {run_id} has no approved requirements.")
    return run, current_version, requirements
