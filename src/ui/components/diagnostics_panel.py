"""Collapsible Advanced Run Diagnostics panel for authorized technical users."""

from __future__ import annotations

import streamlit as st

from src.agents.supervisor import WorkflowSnapshot
from src.config import Settings
from src.ui.context import has_admin_or_evaluator_access
from src.ui.workflow_view import build_graph_display_model


def render_advanced_diagnostics(
    snapshot: WorkflowSnapshot,
    *,
    settings: Settings,
) -> None:
    """Render technical LangGraph/Langfuse diagnostics inside a collapsed expander."""
    if not has_admin_or_evaluator_access(settings):
        return

    expander = st.expander(
        "Advanced Run Diagnostics",
        expanded=False,
        icon=":material/terminal:",
        on_change="rerun",
    )
    if not expander.open:
        return

    with expander:
        st.caption(
            "Technical execution metadata for authorized administrators and evaluators. "
            "Confidential tender text is not displayed here."
        )
        with st.grid(4, min_column_width=180):
            st.metric("Raw status", snapshot.run_status, border=True)
            st.metric("Current step", snapshot.current_step or "—", border=True)
            st.metric("Agent steps", f"{snapshot.total_steps} / {snapshot.max_steps}", border=True)
            st.metric(
                "Elapsed duration",
                f"{snapshot.total_duration_ms} ms"
                if snapshot.total_duration_ms is not None
                else "—",
                border=True,
            )

        st.markdown(
            f"- **Full Run ID:** `{snapshot.run_id}`\n"
            f"- **LangGraph Thread ID:** `{snapshot.thread_id}`\n"
            f"- **Langfuse Trace ID:** `{snapshot.trace_id}`\n"
            f"- **Matrix Version:** `v{snapshot.requirements_version}`\n"
            f"- **AI Cost / Remaining:** `${snapshot.total_cost_usd:.4f}` / "
            f"`${snapshot.remaining_budget_usd:.4f}`"
        )
        if snapshot.trace_url:
            st.link_button(
                "Open Langfuse trace",
                url=snapshot.trace_url,
                icon=":material/open_in_new:",
            )

        nodes = build_graph_display_model(snapshot)
        if nodes:
            rows = [
                {
                    "Node": n.node_id,
                    "Agent": n.agent_name,
                    "Status": n.status_label,
                    "Retries": n.retry_count,
                    "Duration": n.duration_text,
                    "Cost": n.cost_text,
                    "Summary": n.error or n.summary,
                }
                for n in nodes
            ]
            st.dataframe(rows, width="stretch", hide_index=True, alt="Agent execution history")
