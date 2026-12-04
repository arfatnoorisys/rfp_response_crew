"""Shared Tender Analysis workspace & live LangGraph workflow visualization."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import streamlit as st

from src.agents.supervisor import NodeExecutionSnapshot, NodeStatus, WorkflowSnapshot
from src.ui.context import format_language

_STATUS_META: dict[NodeStatus, tuple[str, str]] = {
    "waiting": ("Waiting", ":material/hourglass_empty:"),
    "running": ("Running", ":material/sync:"),
    "paused": ("Paused for approval", ":material/pause_circle:"),
    "completed": ("Completed", ":material/check_circle:"),
    "failed": ("Failed", ":material/error:"),
    "retry_required": ("Retry required", ":material/refresh:"),
    "not_implemented": ("Not yet implemented", ":material/lock_clock:"),
}

_NODE_ORDER: tuple[str, ...] = (
    "requirements_analyst",
    "human_checkpoint_1",
    "researcher",
    "estimator",
    "join_research_and_estimation",
    "writer",
    "compliance_reviewer",
    "checkpoint_2",
)


@dataclass(frozen=True, slots=True)
class GraphNodeDisplay:
    """Pure-Python view model for a single node in the live workflow visualization."""

    node_id: str
    label: str
    agent_name: str
    status: NodeStatus
    status_label: str
    icon: str
    duration_text: str
    cost_text: str
    retry_count: int
    summary: str
    error: str | None


def format_node_status(status: NodeStatus) -> tuple[str, str]:
    """Return (human_label, material_icon) for a workflow node status."""
    return _STATUS_META.get(status, (status.replace("_", " ").capitalize(), ":material/info:"))


def _format_dt(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return dt.strftime("%d/%m/%Y %H:%M:%S UTC")


def build_graph_display_model(
    snapshot: WorkflowSnapshot,
    *,
    include_internal: bool = True,
) -> list[GraphNodeDisplay]:
    """Build ordered, testable node display models directly from WorkflowSnapshot."""
    items: list[GraphNodeDisplay] = []
    for node_id in _NODE_ORDER:
        if not include_internal and node_id == "join_research_and_estimation":
            continue
        node = snapshot.nodes.get(node_id)
        if node is None:
            continue
        status_label, icon = format_node_status(node.status)
        duration_text = f"{node.duration_ms} ms" if node.duration_ms is not None else "—"
        cost_text = f"${node.cost_usd:.4f}" if node.cost_usd > 0 else "$0.0000"
        summary = node.output_summary or status_label
        items.append(
            GraphNodeDisplay(
                node_id=node.node_id,
                label=node.label,
                agent_name=node.agent_name,
                status=node.status,
                status_label=status_label,
                icon=icon,
                duration_text=duration_text,
                cost_text=cost_text,
                retry_count=node.retry_count,
                summary=summary,
                error=node.error_summary,
            )
        )
    return items


def _render_node_card(node: GraphNodeDisplay) -> None:
    with st.container(border=True):
        st.markdown(f"**{node.icon} {node.label}**")
        st.caption(f"Status: **{node.status_label}**")
        if node.status == "failed" and node.error:
            st.caption(f"Error: {node.error}")
        elif node.status == "retry_required" and node.error:
            st.caption(f"Retry: {node.error}")
        else:
            st.caption(node.summary)
        if node.status not in {"waiting", "not_implemented"}:
            st.caption(f"Duration: {node.duration_text} · Cost: {node.cost_text}")


def render_workflow_workspace(
    snapshot: WorkflowSnapshot,
    *,
    key_prefix: str,
) -> None:
    """Render the shared Tender Analysis workflow header, live DAG, and node inspector."""
    display_nodes = {
        n.node_id: n for n in build_graph_display_model(snapshot, include_internal=False)
    }

    with st.container(border=True):
        h_col, r_col = st.columns([4, 1], vertical_alignment="center")
        h_col.subheader(snapshot.tender_name or "Tender run overview")
        if r_col.button(
            "Refresh status",
            icon=":material/refresh:",
            key=f"{key_prefix}_refresh_{snapshot.run_id}",
            width="stretch",
        ):
            st.rerun()

        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Run ID", str(snapshot.run_id)[:8])
        m2.metric("Language", format_language(snapshot.language))
        m3.metric("Workflow status", snapshot.run_status.replace("_", " ").capitalize())
        m4.metric("Current stage", snapshot.workflow_stage.replace("_", " ").capitalize())
        m5.metric(
            "Elapsed duration",
            f"{snapshot.total_duration_ms} ms" if snapshot.total_duration_ms is not None else "—",
        )

        b1, b2, b3, b4 = st.columns(4)
        b1.metric("AI cost so far", f"${snapshot.total_cost_usd:.4f}")
        b2.metric("Remaining budget", f"${snapshot.remaining_budget_usd:.4f}")
        b3.metric("Agent steps", f"{snapshot.total_steps} / {snapshot.max_steps}")
        b4.metric("Matrix version", f"v{snapshot.requirements_version}")

        st.caption(
            f"Full Run ID: `{snapshot.run_id}` · "
            f"Thread ID: `{snapshot.thread_id}` · "
            f"Started: {_format_dt(snapshot.started_at)} · "
            f"Last updated: {_format_dt(snapshot.last_updated_at)} · "
            f"Langfuse trace: `{snapshot.trace_id}`"
        )

        if snapshot.trace_url:
            st.link_button(
                "Open Langfuse trace",
                url=snapshot.trace_url,
                icon=":material/open_in_new:",
            )

    with st.container(border=True):
        st.subheader("Live workflow graph")
        st.caption(
            "Reflects actual LangGraph checkpoint state and persisted PostgreSQL execution records."
        )
        c1, c2, c3, c4 = st.columns(4)
        with c1:
            if "requirements_analyst" in display_nodes:
                _render_node_card(display_nodes["requirements_analyst"])
        with c2:
            if "human_checkpoint_1" in display_nodes:
                _render_node_card(display_nodes["human_checkpoint_1"])
        with c3:
            st.markdown("**Research & Estimation**")
            if "researcher" in display_nodes:
                _render_node_card(display_nodes["researcher"])
            if "estimator" in display_nodes:
                _render_node_card(display_nodes["estimator"])
        with c4:
            if "writer" in display_nodes:
                _render_node_card(display_nodes["writer"])
            if "compliance_reviewer" in display_nodes:
                _render_node_card(display_nodes["compliance_reviewer"])
            if "checkpoint_2" in display_nodes:
                _render_node_card(display_nodes["checkpoint_2"])

    with st.container(border=True):
        st.subheader("Node inspector")
        available_ids = [
            nid
            for nid in _NODE_ORDER
            if nid != "join_research_and_estimation" and nid in snapshot.nodes
        ]
        selected_node_id: Any = st.segmented_control(
            "Select workflow node to inspect",
            options=available_ids,
            default=available_ids[0] if available_ids else None,
            format_func=lambda nid: snapshot.nodes[nid].label,
            key=f"{key_prefix}_inspect_{snapshot.run_id}",
        )
        if selected_node_id and selected_node_id in snapshot.nodes:
            node: NodeExecutionSnapshot = snapshot.nodes[selected_node_id]
            status_label, icon = format_node_status(node.status)
            ic1, ic2, ic3, ic4 = st.columns(4)
            ic1.metric("Agent", node.agent_name)
            ic2.metric("Status", f"{icon} {status_label}")
            ic3.metric(
                "Duration",
                f"{node.duration_ms} ms" if node.duration_ms is not None else "—",
            )
            ic4.metric("Retries", str(node.retry_count))

            st.caption(
                f"Started: {_format_dt(node.started_at)} · "
                f"Completed: {_format_dt(node.completed_at)} · "
                f"Cost: ${node.cost_usd:.4f} · "
                f"Trace ID: `{snapshot.trace_id}`"
            )
            if node.output_summary:
                st.info(node.output_summary, title="Output summary")
            if node.error_summary:
                st.error(node.error_summary, title="Error summary")
