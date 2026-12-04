"""Workspace Dashboard: executive overview of active tenders, pending approvals, and runs."""

from __future__ import annotations

from datetime import UTC
from pathlib import Path

import streamlit as st

from src.services.library_queries import list_tenders
from src.services.requirement_service import list_runs_for_user
from src.ui.context import (
    format_language,
    get_cached_settings,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
)

_PAGES_DIR = Path(__file__).resolve().parent
_WORKSPACE_PAGE = _PAGES_DIR / "tender_analysis.py"
_NEW_TENDER_PAGE = _PAGES_DIR / "new_run.py"

_STAGE_LABELS: dict[str, str] = {
    "requirements_analyst": "Requirements analysis",
    "checkpoint_1_pending": "Awaiting requirements approval",
    "checkpoint_1_approved": "Research & estimation",
    "checkpoint_1_rejected": "Requirements rejected",
    "parallel_research_and_estimation": "Research & estimation",
    "research_and_estimation": "Research & estimation",
    "phase_8_completed": "Ready for proposal draft",
    "parallel_retry_required": "Attention needed: retry",
    "writer": "Proposal drafting",
    "proposal_draft": "Proposal drafting",
    "phase_9_completed": "Ready for compliance review",
    "writer_failed": "Drafting failed",
    "writer_retry_required": "Drafting retry required",
    "compliance_reviewer": "Compliance review",
    "writer_correction_required": "Proposal revision in progress",
    "checkpoint_2_pending": "Awaiting final approval",
    "checkpoint_2_approved": "Ready for DOCX export",
    "checkpoint_2_rejected": "Proposal rejected",
    "proposal_exported": "DOCX ready",
}


def _human_stage(status: str, current_step: str | None) -> str:
    if current_step and current_step in _STAGE_LABELS:
        return _STAGE_LABELS[current_step]
    return status.replace("_", " ").capitalize()


def render_page() -> None:
    """Render the Proposal Manager Workspace Dashboard."""
    st.caption("Overview of active tenders, pending approvals, and recent proposal runs.")

    settings = get_cached_settings()
    auth_actor = require_production_auth(settings, resource_label="Workspace Dashboard")

    with st.container(horizontal=True):
        if st.button("New tender analysis", type="primary", icon=":material/add_circle:"):
            st.switch_page(str(_NEW_TENDER_PAGE))
        if st.button("Open Tender Workspace", icon=":material/workspaces:"):
            st.switch_page(str(_WORKSPACE_PAGE))

    if not is_database_configured(settings):
        st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
        st.stop()
        return

    runs, tenders = run_db_or_stop(
        lambda s: (
            list_runs_for_user(s, created_by=auth_actor, settings=settings, limit=50),
            list_tenders(s, actor=auth_actor, settings=settings),
        )
    ) or ([], [])

    pending_cp1 = [
        r
        for r in runs
        if r.status == "awaiting_approval" or r.current_step == "checkpoint_1_pending"
    ]
    pending_cp2 = [r for r in runs if r.current_step == "checkpoint_2_pending"]
    completed_runs = [r for r in runs if r.current_step == "proposal_exported"]
    attention_runs = [
        r
        for r in runs
        if r.status == "failed"
        or (r.current_step or "") in {"parallel_retry_required", "writer_failed", "review_failed"}
    ]

    with st.grid(4, min_column_width=180):
        st.metric("Active tenders", len(tenders), border=True)
        st.metric(
            "Awaiting your approval",
            len(pending_cp1) + len(pending_cp2),
            border=True,
        )
        st.metric("Completed proposals", len(completed_runs), border=True)
        st.metric("Needs attention", len(attention_runs), border=True)

    tender_titles = {t.id: t.title for t in tenders}

    if pending_cp1 or pending_cp2:
        with st.container(border=True):
            st.subheader("Pending your approval")
            for r in (pending_cp1 + pending_cp2)[:5]:
                title = tender_titles.get(r.tender_document_id, r.name or r.tender_filename)
                gate = (
                    "Final Proposal Approval"
                    if r.current_step == "checkpoint_2_pending"
                    else "Requirements Approval"
                )
                c_info, c_act = st.columns([4, 1], vertical_alignment="center")
                with c_info:
                    st.markdown(f"**{title}** · `Run #{str(r.id)[:8].upper()}`")
                    st.caption(f"{gate} · {format_language(r.language)}")
                with c_act:
                    if st.button(
                        "Review now",
                        type="primary",
                        key=f"dash_review_{r.id}",
                        width="stretch",
                    ):
                        section = (
                            "checkpoint_2_export"
                            if r.current_step == "checkpoint_2_pending"
                            else "checkpoint_1"
                        )
                        st.switch_page(
                            str(_WORKSPACE_PAGE),
                            query_params={"run_id": str(r.id), "section": section},
                        )

    with st.container(border=True):
        st.subheader("Recent tender runs")
        if not runs:
            st.info("No tender runs recorded yet. Start one from New Tender.")
            return

        rows = []
        run_labels: dict[str, str] = {}
        for r in runs[:15]:
            title = tender_titles.get(r.tender_document_id, r.name or r.tender_filename)
            stage_label = _human_stage(r.status, r.current_step)
            created_str = r.created_at.astimezone(UTC).strftime("%d/%m/%Y %H:%M")
            rows.append(
                {
                    "Run": f"#{str(r.id)[:8].upper()}",
                    "Tender": title,
                    "Language": format_language(r.language),
                    "Stage": stage_label,
                    "Updated": created_str,
                }
            )
            run_labels[str(r.id)] = f"#{str(r.id)[:8].upper()} · {title} ({stage_label})"

        st.dataframe(rows, width="stretch", hide_index=True, alt="Recent tender runs")

        col_sel, col_btn = st.columns([3, 1], vertical_alignment="bottom")
        chosen_id = col_sel.selectbox(
            "Open tender run",
            options=[str(r.id) for r in runs[:15]],
            format_func=lambda rid: run_labels.get(rid, rid),
            key="ws_dash_open_run",
        )
        if col_btn.button(
            "Open workspace",
            type="primary",
            icon=":material/open_in_new:",
            width="stretch",
        ):
            st.switch_page(str(_WORKSPACE_PAGE), query_params={"run_id": chosen_id})


render_page()
