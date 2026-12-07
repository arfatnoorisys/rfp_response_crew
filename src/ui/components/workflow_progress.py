"""Business-first 6-stage workflow progress and status summary component."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import streamlit as st

from src.agents.supervisor import NodeStatus, WorkflowSnapshot
from src.ui.components.cards import render_info_card
from src.ui.context import format_language

StageState = Literal["completed", "current", "waiting", "failed", "rejected"]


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
) -> WorkflowStageItem:
    label, icon, color = _STATE_META[state]
    return WorkflowStageItem(
        order=order,
        title=title,
        section_key=section_key,
        state=state,
        state_label=label,
        icon=icon,
        badge_color=color,
        sub_items=sub_items,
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

    stages = (
        _stage(1, "Requirements Analysis", "requirements", s1),
        _stage(2, "Requirements Approval", "checkpoint_1", s2),
        _stage(
            3,
            "Research & Estimation",
            "research_estimation",
            s3,
            sub_items=research_sub_items,
        ),
        _stage(4, "Proposal Draft", "proposal_draft", s4),
        _stage(5, "Compliance Review", "compliance_review", s5),
        _stage(
            6,
            "Final Approval & Document Delivery",
            "checkpoint_2_export",
            s6,
            sub_items=cp2_sub_items,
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


def _format_updated_parts(dt: datetime | None) -> tuple[str, str | None]:
    if dt is None:
        return "—", None
    return dt.strftime("%d/%m/%Y"), dt.strftime("%H:%M UTC")


def render_status_and_progress(snapshot: WorkflowSnapshot) -> WorkspaceProgress:
    """Render the business-friendly status summary card and 6-stage responsive stepper."""
    progress = build_six_stage_progress(snapshot)
    updated_date, updated_time = _format_updated_parts(snapshot.last_updated_at)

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
            render_info_card("Current stage", progress.current_stage_label)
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

        # Balanced 6-stage grid: 6x1 on desktop, 3x2 on tablet, 1x6 vertical on mobile.
        with st.grid(6, min_column_width=145, gap="small"):
            for stg in progress.stages:
                with st.container(border=True, height="stretch"):
                    st.markdown(f"{stg.icon} **{stg.order}. {stg.title}**")
                    st.badge(stg.state_label, color=stg.badge_color)
                    for sub_name, sub_status in stg.sub_items:
                        st.caption(f"{sub_name}: {sub_status}")

    return progress
