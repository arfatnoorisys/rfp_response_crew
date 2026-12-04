"""Run History page: inspect previous tender runs and open any run in the unified workspace."""

from __future__ import annotations

from datetime import UTC
from pathlib import Path
from uuid import UUID

import pandas as pd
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

_WORKSPACE_PAGE = Path(__file__).resolve().parent / "tender_analysis.py"


def _format_outcome(status: str, current_step: str | None) -> str:
    if current_step == "phase_8_completed":
        return "Research & estimation complete"
    if status == "rejected":
        return "Rejected at Checkpoint 1"
    if status == "awaiting_approval":
        return "Awaiting Checkpoint 1"
    if status == "failed":
        return "Failed / retry required"
    return status.replace("_", " ").capitalize()


def render_page() -> None:
    """Render the Run History table and workspace launcher."""
    st.caption(
        "Review previous tender processing runs, AI costs, durations, and outcomes. "
        "Open any run in the Tender Analysis Workspace."
    )

    settings = get_cached_settings()
    auth_actor = require_production_auth(settings, resource_label="Run history")
    if not is_database_configured(settings):
        st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
        st.stop()
        return

    runs, tenders = run_db_or_stop(
        lambda s: (
            list_runs_for_user(s, created_by=auth_actor, settings=settings),
            list_tenders(s, actor=auth_actor, settings=settings),
        )
    ) or ([], [])

    if not runs:
        st.info("No tender runs recorded yet. Start one from New run.")
        st.stop()
        return

    tender_titles = {t.id: t.title for t in tenders}
    rows = []
    run_labels: dict[str, str] = {}
    for r in runs:
        title = tender_titles.get(r.tender_document_id, r.name or r.tender_filename)
        duration_text = "—"
        if r.started_at is not None:
            end_ref = r.completed_at or r.updated_at
            if end_ref is not None:
                ms = max(0, int((end_ref - r.started_at).total_seconds() * 1000))
                duration_text = f"{ms} ms"
        created_str = r.created_at.astimezone(UTC).strftime("%d/%m/%Y %H:%M UTC")
        outcome = _format_outcome(r.status, r.current_step)
        rows.append(
            {
                "Run ID": str(r.id)[:8],
                "Tender": title,
                "Language": format_language(r.language),
                "Status": r.status.replace("_", " ").capitalize(),
                "Stage": (r.current_step or r.status).replace("_", " ").capitalize(),
                "Cost (USD)": f"${r.total_cost_usd:.4f}",
                "Duration": duration_text,
                "Outcome": outcome,
                "Created": created_str,
            }
        )
        run_labels[str(r.id)] = f"{str(r.id)[:8]} · {title} · {outcome}"

    st.dataframe(
        pd.DataFrame(rows),
        width="stretch",
        hide_index=True,
        alt="Tender run history table",
    )

    col_sel, col_btn = st.columns([3, 1], vertical_alignment="bottom")
    selected_rid = col_sel.selectbox(
        "Select run to open",
        options=[str(r.id) for r in runs],
        format_func=lambda rid: run_labels.get(rid, rid),
        key="run_history_select",
    )
    if col_btn.button(
        "Open workspace",
        type="primary",
        icon=":material/open_in_new:",
        width="stretch",
    ):
        st.switch_page(str(_WORKSPACE_PAGE), query_params={"run_id": str(UUID(selected_rid))})


render_page()
