"""Business-first 6-stage workflow progress and status summary component."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

import streamlit as st

from src.agents.supervisor import NodeExecutionSnapshot, NodeStatus, WorkflowSnapshot
from src.ui.components.cards import render_info_card
from src.ui.context import format_language

if TYPE_CHECKING:
    from src.ui.workflow_navigation import WorkflowNavigationState

StageState = Literal["completed", "current", "waiting", "failed", "rejected"]
DetailStageState = Literal[
    "completed",
    "running",
    "awaiting_approval",
    "failed",
    "blocked",
    "not_started",
]


@dataclass(frozen=True, slots=True)
class WorkflowStageItem:
    """Single stage in the 6-step business workflow stepper."""

    order: int
    title: str
    section_key: str
    state: StageState
    state_label: str
    icon: str
    badge_color: str
    sub_items: tuple[tuple[str, str], ...] = ()
    detail_state: DetailStageState = "not_started"


@dataclass(frozen=True, slots=True)
class WorkspaceProgress:
    """High-level business progress summary derived from WorkflowSnapshot."""

    short_run_ref: str
    tender_name: str
    language_label: str
    overall_status_label: str
    overall_status_color: str
    current_stage_label: str
    completed_stages: int
    total_stages: int
    stages: tuple[WorkflowStageItem, ...]


_STATE_META: dict[StageState, tuple[str, str, str]] = {
    "completed": ("Completed", ":material/check_circle:", "green"),
    "current": ("In progress", ":material/radio_button_checked:", "blue"),
    "waiting": ("Waiting", ":material/radio_button_unchecked:", "gray"),
    "failed": ("Attention needed", ":material/error:", "red"),
    "rejected": ("Rejected", ":material/cancel:", "orange"),
}


def _map_node_state(status: NodeStatus, *, is_current_hint: bool = False) -> StageState:
    if status == "completed":
        return "completed"
    if status in {"failed", "retry_required"}:
        return "failed"
    if status in {"running", "paused"} or is_current_hint:
        return "current"
    return "waiting"


def _stage(
    order: int,
    title: str,
    section_key: str,
    state: StageState,
    *,
    sub_items: tuple[tuple[str, str], ...] = (),
    is_approval_gate: bool = False,
    is_blocked: bool = False,
) -> WorkflowStageItem:
    label, icon, color = _STATE_META[state]
    if state == "completed":
        detail_state: DetailStageState = "completed"
    elif state == "failed":
        detail_state = "failed"
    elif state == "rejected":
        detail_state = "blocked"
    elif state == "current":
        if is_approval_gate:
            detail_state = "awaiting_approval"
            label = "Awaiting approval"
            icon = ":material/pending_actions:"
            color = "orange"
        else:
            detail_state = "running"
            label = "Running"
            icon = ":material/sync:"
            color = "blue"
    elif is_blocked:
        detail_state = "blocked"
        label = "Blocked"
        icon = ":material/block:"
        color = "gray"
    else:
        detail_state = "not_started"
        label = "Not started"
    return WorkflowStageItem(
        order=order,
        title=title,
        section_key=section_key,
        state=state,
        state_label=label,
        icon=icon,
        badge_color=color,
        sub_items=sub_items,
        detail_state=detail_state,
    )


def build_six_stage_progress(snapshot: WorkflowSnapshot) -> WorkspaceProgress:
    """Project authoritative WorkflowSnapshot into 6 business-facing proposal stages."""
    nodes = snapshot.nodes
    step = snapshot.current_step or ""

    # 1. Requirements Analysis
    s1 = _map_node_state(nodes["requirements_analyst"].status)

    # 2. Requirements Approval (Checkpoint 1)
    cp1_node = nodes["human_checkpoint_1"]
    post_cp1_steps = {
        "checkpoint_1_approved",
        "parallel_research_and_estimation",
        "research_and_estimation",
        "phase_8_completed",
        "writer",
        "proposal_draft",
        "phase_9_completed",
        "compliance_reviewer",
        "writer_correction_required",
        "checkpoint_2_pending",
        "checkpoint_2_approved",
        "checkpoint_2_rejected",
        "proposal_exported",
    }
    if snapshot.run_status == "rejected" and step in {"checkpoint_1_rejected", ""}:
        s2: StageState = "rejected"
    elif cp1_node.status == "completed" or step in post_cp1_steps:
        s2 = "completed"
    elif (
        snapshot.is_paused_at_checkpoint_1
        or snapshot.run_status == "awaiting_approval"
        or step == "checkpoint_1_pending"
    ):
        s2 = "current"
    else:
        s2 = _map_node_state(cp1_node.status)

    # 3. Research and Estimation (Researcher + Estimator grouped as sub-processes)
    r_stat = nodes["researcher"].status
    e_stat = nodes["estimator"].status
    r_state = _map_node_state(r_stat)
    e_state = _map_node_state(e_stat)
    if "failed" in (r_stat, e_stat) or "retry_required" in (r_stat, e_stat):
        s3: StageState = "failed"
    elif r_stat == "completed" and e_stat == "completed":
        s3 = "completed"
    elif (
        "running" in (r_stat, e_stat)
        or "completed" in (r_stat, e_stat)
        or step
        in {
            "checkpoint_1_approved",
            "parallel_research_and_estimation",
            "research_and_estimation",
        }
    ):
        s3 = "current"
    else:
        s3 = "waiting"

    research_sub_items = (
        ("Researcher", _STATE_META[r_state][0]),
        ("Estimator", _STATE_META[e_state][0]),
    )

    # 4. Proposal Draft
    w_stat = nodes["writer"].status
    if w_stat in {"failed", "retry_required"} or step in {"writer_failed", "writer_retry_required"}:
        s4: StageState = "failed"
    elif w_stat == "completed" or step in {
        "phase_9_completed",
        "compliance_reviewer",
        "checkpoint_2_pending",
        "checkpoint_2_approved",
        "proposal_exported",
    }:
        s4 = "completed"
    elif (
        w_stat == "running"
        or step
        in {
            "writer",
            "proposal_draft",
            "writer_correction_required",
            "phase_8_completed",
        }
        or (s3 == "completed" and w_stat == "waiting")
    ):
        s4 = "current"
    else:
        s4 = "waiting"

    # 5. Compliance Review
    c_stat = nodes["compliance_reviewer"].status
    if c_stat in {"failed", "retry_required"} or step == "review_failed":
        s5: StageState = "failed"
    elif c_stat == "completed" or step in {
        "checkpoint_2_pending",
        "checkpoint_2_approved",
        "proposal_exported",
    }:
        s5 = "completed"
    elif c_stat == "running" or step in {"compliance_reviewer", "phase_9_completed"}:
        s5 = "current"
    else:
        s5 = "waiting"

    # 6. Final Approval & Document Delivery (Checkpoint 2 + DOCX generation/download)
    cp2_node = nodes["checkpoint_2"]
    cp2_stat = cp2_node.status
    cp2_summary = (cp2_node.output_summary or "").lower()
    if step == "checkpoint_2_rejected" or (
        snapshot.run_status == "rejected" and step not in {"checkpoint_1_rejected", ""}
    ):
        s6: StageState = "rejected"
        cp2_sub_items: tuple[tuple[str, str], ...] = (
            ("Approval", "Rejected"),
            ("Document", "Blocked"),
        )
    elif step == "proposal_exported" or (
        cp2_stat == "completed" and "exported docx" in cp2_summary
    ):
        s6 = "completed"
        cp2_sub_items = (
            ("Approval", "Approved"),
            ("Document", "Ready"),
        )
    elif cp2_stat == "completed" or step == "checkpoint_2_approved":
        s6 = "current"
        cp2_sub_items = (
            ("Approval", "Approved"),
            ("Document", "Generation pending"),
        )
    elif snapshot.is_paused_at_checkpoint_2 or step == "checkpoint_2_pending":
        s6 = "current"
        cp2_sub_items = (
            ("Approval", "Pending approval"),
            ("Document", "Waiting"),
        )
    else:
        s6 = "waiting"
        cp2_sub_items = ()

    cp1_blocked = snapshot.run_status == "rejected" or s1 == "failed"
    cp2_blocked = (
        cp1_blocked or s2 == "rejected" or s3 == "failed" or s4 == "failed" or s5 == "failed"
    )
    stages = (
        _stage(1, "Requirements Analysis", "requirements", s1),
        _stage(
            2,
            "Requirements Approval",
            "checkpoint_1",
            s2,
            is_approval_gate=True,
            is_blocked=s1 == "failed",
        ),
        _stage(
            3,
            "Research & Estimation",
            "research_estimation",
            s3,
            sub_items=research_sub_items,
            is_blocked=cp1_blocked or s2 == "rejected",
        ),
        _stage(
            4,
            "Proposal Draft",
            "proposal_draft",
            s4,
            is_blocked=cp1_blocked or s2 == "rejected" or s3 == "failed",
        ),
        _stage(
            5,
            "Compliance Review",
            "compliance_review",
            s5,
            is_blocked=cp1_blocked or s2 == "rejected" or s3 == "failed" or s4 == "failed",
        ),
        _stage(
            6,
            "Final Approval & Document Delivery",
            "checkpoint_2_export",
            s6,
            sub_items=cp2_sub_items,
            is_approval_gate=step != "checkpoint_2_approved",
            is_blocked=cp2_blocked,
        ),
    )

    completed_count = sum(1 for stg in stages if stg.state == "completed")
    current_stage = next(
        (stg.title for stg in stages if stg.state in {"current", "failed", "rejected"}),
        "Complete" if completed_count == len(stages) else "Requirements Analysis",
    )

    if step == "proposal_exported":
        overall_label, overall_color = "Proposal Ready", "green"
    elif snapshot.run_status == "rejected" or step in {
        "checkpoint_1_rejected",
        "checkpoint_2_rejected",
    }:
        overall_label, overall_color = "Rejected", "orange"
    elif snapshot.run_status == "failed" or any(stg.state == "failed" for stg in stages):
        overall_label, overall_color = "Needs Attention", "red"
    elif s2 == "current" or (s6 == "current" and step != "checkpoint_2_approved"):
        overall_label, overall_color = "Awaiting Your Approval", "orange"
    else:
        overall_label, overall_color = "In Progress", "blue"

    return WorkspaceProgress(
        short_run_ref=f"Run #{str(snapshot.run_id)[:8].upper()}",
        tender_name=snapshot.tender_name or "Untitled Tender",
        language_label=format_language(snapshot.language),
        overall_status_label=overall_label,
        overall_status_color=overall_color,
        current_stage_label=current_stage,
        completed_stages=completed_count,
        total_stages=len(stages),
        stages=stages,
    )


def describe_current_activity(snapshot: WorkflowSnapshot, progress: WorkspaceProgress) -> str:
    """Return a concise, state-driven description of what the workflow is doing."""
    step = snapshot.current_step or ""
    if step == "proposal_exported":
        return "Approved and exported as a Word (.docx) deliverable. Ready for download."
    if snapshot.run_status == "rejected" or step in {
        "checkpoint_1_rejected",
        "checkpoint_2_rejected",
    }:
        return "Workflow stopped because the proposal or requirements matrix was rejected."
    if snapshot.run_status == "failed" or any(s.state == "failed" for s in progress.stages):
        return "Execution paused due to an error. Inspect the active stage below to retry safely."
    if progress.stages[1].state == "current":
        return (
            "Requirements extraction complete. Review and approve the compliance matrix below "
            "to run research, estimation, drafting, and compliance review."
        )
    if step == "checkpoint_2_approved":
        return "Final approval recorded. Word (.docx) generation is pending below."
    if progress.stages[5].state == "current":
        return (
            "Drafting and compliance review complete. Review the proposal below and approve "
            "to generate the final Word (.docx) document."
        )
    if step in {
        "checkpoint_1_approved",
        "parallel_research_and_estimation",
        "research_and_estimation",
    }:
        return "Researcher and Estimator are running in parallel."
    if step in {"phase_8_completed", "writer", "proposal_draft"}:
        return "Research and estimation completed. The Writer is preparing the proposal."
    if step in {"phase_9_completed", "compliance_reviewer", "writer_correction_required"}:
        return "Proposal draft ready. Compliance Reviewer is checking requirements and evidence."
    return "Requirements Analyst is extracting requirements from the tender."


def _format_updated_parts(dt: datetime | None) -> tuple[str, str | None]:
    if dt is None:
        return "—", None
    return dt.strftime("%d/%m/%Y"), dt.strftime("%H:%M UTC")


def _format_exec_dt(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return dt.strftime("%d/%m/%Y %H:%M UTC")


def _render_execution_details(snapshot: WorkflowSnapshot) -> None:
    """Render collapsible agent execution timeline without exposing Parallel Join."""
    ordered_nodes = (
        ("requirements_analyst", "1. Requirements Analyst"),
        ("human_checkpoint_1", "2. Checkpoint 1 (Requirements Approval)"),
        ("researcher", "3a. Researcher (Parallel)"),
        ("estimator", "3b. Estimator (Parallel)"),
        ("writer", "4. Proposal Writer"),
        ("compliance_reviewer", "5. Compliance Reviewer"),
        ("checkpoint_2", "6. Final Approval & DOCX Delivery"),
    )
    with st.expander("Execution details", expanded=False, icon=":material/monitoring:"):
        for node_id, display_label in ordered_nodes:
            node: NodeExecutionSnapshot | None = snapshot.nodes.get(node_id)
            if node is None:
                continue
            status_text = node.status.replace("_", " ").capitalize()
            dur_text = f"{node.duration_ms} ms" if node.duration_ms is not None else "—"
            summary = node.error_summary or node.output_summary or status_text
            st.markdown(
                f"**{display_label}** · `{status_text}` · "
                f"Started: {_format_exec_dt(node.started_at)} · "
                f"Completed: {_format_exec_dt(node.completed_at)} · "
                f"Duration: {dur_text} · Retries: {node.retry_count} · Cost: `${node.cost_usd:.4f}`"
            )
            st.caption(summary)
        if snapshot.trace_url:
            st.link_button(
                "Open Langfuse trace",
                url=snapshot.trace_url,
                icon=":material/open_in_new:",
            )


def render_status_and_progress(snapshot: WorkflowSnapshot) -> WorkspaceProgress:
    """Render compact workflow status summary and collapsible execution details."""
    progress = build_six_stage_progress(snapshot)
    updated_date, updated_time = _format_updated_parts(snapshot.last_updated_at)
    current_stg = next(
        (stg for stg in progress.stages if stg.state in {"current", "failed", "rejected"}),
        None,
    )
    stage_display = (
        f"Stage {current_stg.order} of {progress.total_stages}: {current_stg.title}"
        if current_stg is not None
        else f"{progress.completed_stages} of {progress.total_stages}: Complete"
    )
    activity_text = describe_current_activity(snapshot, progress)

    with st.container(border=True):
        top_left, top_right = st.columns([4, 1], vertical_alignment="center")
        with top_left:
            st.markdown(f"### {progress.tender_name}")
            with st.container(horizontal=True):
                st.badge(progress.short_run_ref, color="gray")
                st.badge(progress.language_label, icon=":material/translate:", color="blue")
                st.badge(progress.overall_status_label, color=progress.overall_status_color)
        with top_right:
            if st.button(
                "Refresh status",
                icon=":material/refresh:",
                key=f"ws_refresh_{snapshot.run_id}",
                width="stretch",
            ):
                st.rerun()

        with st.grid(4, min_column_width=190, gap="small"):
            render_info_card("Current stage", stage_display)
            render_info_card(
                "Workflow progress",
                f"{progress.completed_stages} of {progress.total_stages} stages",
            )
            render_info_card(
                "AI budget used",
                f"${snapshot.total_cost_usd:.2f} / ${snapshot.budget_usd:.2f}",
                secondary=f"Remaining: ${snapshot.remaining_budget_usd:.2f}",
            )
            render_info_card(
                "Last updated",
                updated_date,
                secondary=updated_time,
            )

        st.progress(progress.completed_stages / progress.total_stages)
        if progress.overall_status_label == "Awaiting Your Approval":
            st.warning(activity_text, icon=":material/pending_actions:")
        elif progress.overall_status_label == "Needs Attention":
            st.error(activity_text, icon=":material/error:")
        else:
            st.caption(activity_text)

        _render_execution_details(snapshot)

    return progress


_SHORT_STAGE_LABELS: dict[str, str] = {
    "requirements": "1 Requirements",
    "checkpoint_1": "2 Approval",
    "research_estimation": "3 Research & Est.",
    "proposal_draft": "4 Proposal Draft",
    "compliance_review": "5 Review",
    "checkpoint_2_export": "6 Final Approval",
}


def render_stage_navigator(
    nav_state: WorkflowNavigationState,
    progress: WorkspaceProgress | None,
    *,
    run_key: str,
    on_navigate: Callable[[str], None],
    has_unsaved_edits: bool = False,
) -> None:
    """Render the compact 6-stage navigator with Back/Next controls."""
    accessible = set(nav_state.accessible_stages)
    stages = progress.stages if progress is not None else ()

    with st.container(border=True):
        cols = st.columns(
            [0.85, 1.35, 1.15, 1.55, 1.35, 1.05, 1.35, 0.85],
            vertical_alignment="center",
        )
        with cols[0]:
            if st.button(
                "Back",
                icon=":material/arrow_back:",
                disabled=(not nav_state.can_go_back) or has_unsaved_edits,
                key=f"ws_nav_back_{run_key}_{nav_state.viewing_stage}",
                width="stretch",
            ):
                if nav_state.back_stage:
                    on_navigate(nav_state.back_stage)

        if stages:
            for idx, stg in enumerate(stages):
                is_viewing = stg.section_key == nav_state.viewing_stage
                is_accessible = stg.section_key in accessible
                short_label = _SHORT_STAGE_LABELS.get(stg.section_key, f"{stg.order} {stg.title}")
                with cols[idx + 1]:
                    if st.button(
                        short_label,
                        icon=stg.icon,
                        type="primary" if is_viewing else "secondary",
                        disabled=(not is_accessible) or (has_unsaved_edits and not is_viewing),
                        help=f"{stg.title}: {stg.state_label}",
                        key=f"ws_nav_stg_{run_key}_{stg.section_key}",
                        width="stretch",
                    ):
                        on_navigate(stg.section_key)
        else:
            for idx, (sec_key, short_label) in enumerate(_SHORT_STAGE_LABELS.items()):
                is_viewing = sec_key == nav_state.viewing_stage
                is_accessible = sec_key in accessible
                with cols[idx + 1]:
                    if st.button(
                        short_label,
                        icon=":material/radio_button_checked:"
                        if is_viewing
                        else ":material/radio_button_unchecked:",
                        type="primary" if is_viewing else "secondary",
                        disabled=not is_accessible,
                        key=f"ws_nav_stg_{run_key}_{sec_key}",
                        width="stretch",
                    ):
                        on_navigate(sec_key)

        with cols[7]:
            if st.button(
                "Next",
                icon=":material/arrow_forward:",
                disabled=(not nav_state.can_go_next) or has_unsaved_edits,
                key=f"ws_nav_next_{run_key}_{nav_state.viewing_stage}",
                width="stretch",
            ):
                if nav_state.next_stage:
                    on_navigate(nav_state.next_stage)

        if has_unsaved_edits:
            st.warning(
                "You have unsaved compliance matrix edits. Save or discard your changes before "
                "navigating to another stage.",
                icon=":material/warning:",
            )
        elif nav_state.next_disabled_reason:
            st.caption(f":material/info: {nav_state.next_disabled_reason}")

        if nav_state.is_viewing_history and progress is not None:
            active_item = next(
                (s for s in progress.stages if s.section_key == nav_state.active_stage),
                None,
            )
            active_label = (
                f"Stage {active_item.order}: {active_item.title} ({active_item.state_label})"
                if active_item
                else nav_state.active_stage
            )
            hist_col, ret_col = st.columns([4, 1.4], vertical_alignment="center")
            hist_col.info(
                f"Viewing historical stage. Current workflow position: **{active_label}**.",
                icon=":material/history:",
            )
            if ret_col.button(
                "Return to current stage",
                type="primary",
                icon=":material/shortcut:",
                disabled=has_unsaved_edits,
                key=f"ws_nav_return_{run_key}",
                width="stretch",
            ):
                on_navigate(nav_state.active_stage)
