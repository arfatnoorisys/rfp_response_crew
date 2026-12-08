"""Pure-Python 6-stage workflow navigation state machine decoupled from Streamlit."""

from __future__ import annotations

from dataclasses import dataclass

from src.agents.supervisor import WorkflowSnapshot
from src.ui.components.workflow_progress import WorkspaceProgress

STAGE_ORDER: tuple[str, ...] = (
    "requirements",
    "checkpoint_1",
    "research_estimation",
    "proposal_draft",
    "compliance_review",
    "checkpoint_2_export",
)

STAGE_SHORT_LABELS: dict[str, str] = {
    "requirements": "1 Requirements",
    "checkpoint_1": "2 Approval",
    "research_estimation": "3 Research & Estimation",
    "proposal_draft": "4 Proposal Draft",
    "compliance_review": "5 Review",
    "checkpoint_2_export": "6 Final Approval",
}


@dataclass(frozen=True, slots=True)
class WorkflowNavigationState:
    """Authoritative separation of active execution stage and user viewing stage."""

    active_stage: str
    viewing_stage: str
    accessible_stages: tuple[str, ...]
    can_go_back: bool
    back_stage: str | None
    can_go_next: bool
    next_stage: str | None
    next_disabled_reason: str | None
    is_viewing_history: bool


def resolve_active_stage(snapshot: WorkflowSnapshot | None) -> str:
    """Return the authoritative 6-stage key from persisted WorkflowSnapshot."""
    if snapshot is None:
        return "requirements"
    if getattr(snapshot, "is_paused_at_checkpoint_2", False) is True or snapshot.current_step in {
        "checkpoint_2_pending",
        "checkpoint_2_approved",
        "checkpoint_2_rejected",
        "proposal_exported",
    }:
        return "checkpoint_2_export"
    if snapshot.current_step in {
        "compliance_reviewer",
        "writer_correction_required",
        "review_failed",
    }:
        return "compliance_review"
    if snapshot.current_step in {
        "writer",
        "proposal_draft",
        "phase_9_completed",
        "writer_failed",
        "writer_retry_required",
    }:
        return "proposal_draft"
    if snapshot.current_step in {
        "checkpoint_1_approved",
        "parallel_research_and_estimation",
        "research_and_estimation",
        "phase_8_completed",
        "parallel_retry_required",
    }:
        return "research_estimation"
    if (
        getattr(snapshot, "is_paused_at_checkpoint_1", False) is True
        or snapshot.run_status == "awaiting_approval"
        or snapshot.current_step in {"checkpoint_1_pending", "checkpoint_1_rejected"}
        or (
            "requirements_analyst" in getattr(snapshot, "nodes", {})
            and snapshot.nodes["requirements_analyst"].status == "completed"
        )
    ):
        return "checkpoint_1"
    return "requirements"


def get_accessible_stages(
    snapshot: WorkflowSnapshot | None,
    progress: WorkspaceProgress | None,
) -> tuple[str, ...]:
    """Return stage keys that may be viewed without bypassing checkpoints or running stages."""
    if snapshot is None or progress is None:
        return ("requirements",)

    accessible: list[str] = []
    for stg in progress.stages:
        accessible.append(stg.section_key)
        if stg.state != "completed":
            break
    if not accessible:
        return ("requirements",)
    return tuple(accessible)


def _next_blocked_reason(
    viewing_stage: str,
    snapshot: WorkflowSnapshot | None,
    progress: WorkspaceProgress | None,
) -> str | None:
    if viewing_stage == "checkpoint_2_export":
        return None
    if snapshot is None or progress is None:
        return "Start requirements analysis before proceeding."

    idx = STAGE_ORDER.index(viewing_stage)
    stg_state = progress.stages[idx].state
    if viewing_stage == "requirements":
        if stg_state == "failed":
            return "Requirements analysis failed; retry before proceeding."
        return "Wait for requirements analysis to complete."
    if viewing_stage == "checkpoint_1":
        if stg_state == "rejected" or snapshot.run_status == "rejected":
            return "Requirements matrix was rejected; downstream stages are blocked."
        return "Approve the requirements matrix to continue."
    if viewing_stage == "research_estimation":
        if stg_state == "failed":
            return "Retry the failed branch before proceeding."
        return "Wait for both Researcher and Estimator to complete."
    if viewing_stage == "proposal_draft":
        if stg_state == "failed":
            return "Retry proposal drafting before proceeding."
        return "Wait for the proposal draft to complete."
    if viewing_stage == "compliance_review":
        if stg_state == "failed":
            return "Retry compliance review before proceeding."
        return "Complete compliance review before final approval."
    return "Complete the current stage before proceeding."


def build_navigation_state(
    snapshot: WorkflowSnapshot | None,
    progress: WorkspaceProgress | None,
    *,
    requested_stage: str | None = None,
    run_changed: bool = False,
) -> WorkflowNavigationState:
    """Compute validated UI navigation state from authoritative workflow state."""
    active_stage = resolve_active_stage(snapshot)
    accessible = get_accessible_stages(snapshot, progress)

    if run_changed or not requested_stage or requested_stage not in accessible:
        viewing_stage = active_stage if active_stage in accessible else accessible[-1]
    else:
        viewing_stage = requested_stage

    idx = STAGE_ORDER.index(viewing_stage)
    back_stage = STAGE_ORDER[idx - 1] if idx > 0 and STAGE_ORDER[idx - 1] in accessible else None
    next_candidate = STAGE_ORDER[idx + 1] if idx + 1 < len(STAGE_ORDER) else None
    next_stage = next_candidate if next_candidate and next_candidate in accessible else None
    disabled_reason = (
        None
        if next_stage is not None or next_candidate is None
        else _next_blocked_reason(viewing_stage, snapshot, progress)
    )

    return WorkflowNavigationState(
        active_stage=active_stage,
        viewing_stage=viewing_stage,
        accessible_stages=accessible,
        can_go_back=back_stage is not None,
        back_stage=back_stage,
        can_go_next=next_stage is not None,
        next_stage=next_stage,
        next_disabled_reason=disabled_reason,
        is_viewing_history=viewing_stage != active_stage,
    )
