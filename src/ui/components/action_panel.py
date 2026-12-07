"""Focused Next Action panel guiding the proposal manager to the single clearest step."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import streamlit as st

from src.agents.supervisor import WorkflowSnapshot

ActionSeverity = Literal["info", "warning", "error", "success"]


@dataclass(frozen=True, slots=True)
class NextAction:
    """Single primary action recommended to the business user."""

    severity: ActionSeverity
    title: str
    description: str
    button_label: str | None
    target_section: str | None


def resolve_next_action(snapshot: WorkflowSnapshot) -> NextAction | None:
    """Determine the single clearest next action from authoritative workflow state."""
    step = snapshot.current_step or ""

    if snapshot.run_status == "rejected" or step == "checkpoint_2_rejected":
        return NextAction(
            severity="error",
            title="This proposal run has been rejected",
            description=(
                "Downstream work is stopped. Review the recorded rejection reason or start a "
                "new tender run."
            ),
            button_label=None,
            target_section=None,
        )

    if step == "proposal_exported":
        return NextAction(
            severity="success",
            title="Proposal ready for download",
            description=(
                "The proposal has been approved and exported as a formatted Word (.docx) document."
            ),
            button_label="Go to DOCX Download",
            target_section="checkpoint_2_export",
        )

    if step == "checkpoint_2_approved":
        return NextAction(
            severity="info",
            title="Next step: Generate Word (.docx) export",
            description=(
                "Final approval is recorded. Open Final Approval & Document Delivery to generate "
                "and download the deliverable."
            ),
            button_label="Open Final Approval & Delivery",
            target_section="checkpoint_2_export",
        )

    if snapshot.is_paused_at_checkpoint_2 or step == "checkpoint_2_pending":
        return NextAction(
            severity="warning",
            title="Your action required: Final proposal approval",
            description=(
                "Review the proposal, compliance coverage, and commercial figures before approving "
                "the final document."
            ),
            button_label="Review & Approve Final Proposal",
            target_section="checkpoint_2_export",
        )

    if snapshot.is_paused_at_checkpoint_1 or snapshot.run_status == "awaiting_approval":
        return NextAction(
            severity="warning",
            title="Your action required: Review tender requirements",
            description=(
                "Check the extracted requirements, verify source pages, and approve the matrix "
                "before research and estimation can begin."
            ),
            button_label="Review Requirements",
            target_section="checkpoint_1",
        )

    if step == "parallel_retry_required":
        return NextAction(
            severity="error",
            title="Attention needed: Research or estimation failed",
            description=(
                "One of the parallel stages did not complete. Open Research & Estimation to "
                "inspect the issue and retry without repeating completed work."
            ),
            button_label="Open Research & Estimation",
            target_section="research_estimation",
        )

    if step in {"writer_failed", "writer_retry_required"}:
        return NextAction(
            severity="error",
            title="Attention needed: Proposal drafting failed",
            description=(
                "Draft generation encountered an error. Open Proposal Draft to inspect the "
                "details and retry safely."
            ),
            button_label="Open Proposal Draft",
            target_section="proposal_draft",
        )

    if step == "review_failed":
        return NextAction(
            severity="error",
            title="Attention needed: Compliance review failed",
            description=(
                "Compliance checking encountered an error. Open Compliance Review to retry."
            ),
            button_label="Open Compliance Review",
            target_section="compliance_review",
        )

    if step == "phase_8_completed":
        return NextAction(
            severity="info",
            title="Next step: Generate proposal draft",
            description=(
                "Past-project evidence and effort estimation are complete. Proceed to generate "
                "the 9-section proposal draft."
            ),
            button_label="Open Proposal Draft",
            target_section="proposal_draft",
        )

    if step == "phase_9_completed":
        return NextAction(
            severity="info",
            title="Next step: Run compliance review",
            description=(
                "The proposal draft is ready. Run the compliance check against all mandatory "
                "requirements before final approval."
            ),
            button_label="Open Compliance Review",
            target_section="compliance_review",
        )

    if step == "checkpoint_1_approved":
        return NextAction(
            severity="info",
            title="Next step: Run research and estimation",
            description=(
                "Requirements are approved. Run past-project evidence retrieval and effort "
                "estimation."
            ),
            button_label="Open Research & Estimation",
            target_section="research_estimation",
        )

    if snapshot.run_status == "failed":
        err = snapshot.nodes["requirements_analyst"].error_summary or "Analysis failed."
        return NextAction(
            severity="error",
            title="Requirements analysis failed",
            description=err,
            button_label="View Requirements",
            target_section="requirements",
        )

    return None


def render_next_action_panel(
    snapshot: WorkflowSnapshot,
    *,
    on_navigate: Callable[[str], None],
    current_section: str | None = None,
) -> None:
    """Render one prominent next-action panel when an action is needed."""
    action = resolve_next_action(snapshot)
    if action is None:
        return

    # Avoid repeating an identical instruction when already viewing the target section.
    already_in_target = (
        current_section is not None
        and action.target_section is not None
        and current_section == action.target_section
    )
    if already_in_target and action.severity in {"info", "success"}:
        return

    render_alert = {
        "info": st.info,
        "warning": st.warning,
        "error": st.error,
        "success": st.success,
    }[action.severity]
    icon_map = {
        "info": ":material/arrow_forward:",
        "warning": ":material/pending_actions:",
        "error": ":material/error:",
        "success": ":material/check_circle:",
    }

    show_button = bool(action.button_label and action.target_section and not already_in_target)
    with st.container(border=True):
        if show_button and action.button_label and action.target_section:
            c_msg, c_btn = st.columns([4, 1.5], vertical_alignment="center")
            with c_msg:
                render_alert(action.description, title=action.title, icon=icon_map[action.severity])
            with c_btn:
                if st.button(
                    action.button_label,
                    type="primary",
                    key=f"ws_next_action_{snapshot.run_id}_{action.target_section}",
                    width="stretch",
                ):
                    on_navigate(action.target_section)
        else:
            render_alert(action.description, title=action.title, icon=icon_map[action.severity])
