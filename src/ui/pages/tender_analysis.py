"""Page 9: Phase 5 Tender Analysis & Compliance Matrix Preview (Read-Only)."""

from __future__ import annotations

from uuid import UUID

import pandas as pd
import streamlit as st

from src.agents.supervisor import run_phase5_analysis
from src.database.session import session_scope
from src.providers.router import ProviderRouter
from src.services.library_queries import list_tenders
from src.services.requirement_service import (
    get_latest_run_for_tender,
    get_run_requirements,
    load_analysis_result,
)
from src.storage.s3 import S3Storage
from src.ui.context import (
    format_language,
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
)


def render_page() -> None:
    """Render the Phase 5 Tender Analysis & Read-Only Compliance Matrix page."""
    st.caption(
        "Deterministic Supervisor & Requirements Analyst: page-aware PDF extraction, "
        "requirements classification, contradiction detection, and read-only compliance matrix."
    )

    settings = get_cached_settings()
    auth_actor = require_production_auth(settings, resource_label="Tender Requirements Analysis")
    if not is_database_configured(settings):
        st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
        st.stop()
        return

    tenders = run_db_or_stop(list_tenders) or []
    if not tenders:
        st.info("No tender documents found. Upload a tender PDF in Document Upload first.")
        st.stop()
        return

    tender_map = {t.id: f"{t.title} ({format_language(t.language)})" for t in tenders}
    selected_tid = st.selectbox(
        "Select tender document",
        options=[str(t.id) for t in tenders],
        format_func=lambda tid: tender_map.get(UUID(tid), tid),
        key="p5_tender_select",
    )
    if not selected_tid:
        st.stop()
        return
    tender_uuid = UUID(selected_tid)

    latest_run, latest_reqs, latest_result = run_db_or_stop(
        lambda s: (
            run := get_latest_run_for_tender(s, tender_uuid, created_by=auth_actor),
            get_run_requirements(s, run.id) if run is not None else [],
            load_analysis_result(s, run.id) if run is not None else None,
        )
    ) or (None, [], None)

    col_btn, _ = st.columns([1, 3])
    if col_btn.button("Run / Resume Analysis", type="primary", icon=":material/play_arrow:"):
        try:
            storage = S3Storage(settings)
            router = ProviderRouter.from_settings(settings)
            with st.spinner("Extracting PDF pages and running Requirements Analyst..."):
                with session_scope() as session:
                    outcome = run_phase5_analysis(
                        session,
                        storage=storage,
                        router=router,
                        tender_document_id=tender_uuid,
                        run_id=latest_run.id if latest_run else None,
                        actor=auth_actor,
                    )
            msg = (
                "Reused persisted analysis result (0 new AI calls)."
                if outcome.reused_persisted_result
                else f"Completed analysis (${outcome.total_cost_usd:.4f})."
            )
            st.success(msg)
            st.rerun()
        except Exception as exc:
            st.error(f"Analysis failed: {format_ui_error(exc)}")

    if latest_run is None:
        st.info("No analysis run recorded yet for this tender.")
        st.stop()
        return

    with st.container(border=True):
        st.subheader("Run status & metrics")
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Run status", latest_run.status)
        c2.metric(
            "Pages processed",
            len(latest_result.pages_processed) if latest_result else 0,
        )
        must_count = sum(1 for r in latest_reqs if r.priority.lower() == "must")
        should_count = sum(1 for r in latest_reqs if r.priority.lower() == "should")
        c3.metric("Must requirements", must_count)
        c4.metric("Should requirements", should_count)
        c5.metric("AI cost (USD)", f"${latest_run.total_cost_usd:.4f}")

    if latest_run.error_message:
        st.error(f"Last run error: {latest_run.error_message}")

    if latest_result is not None:
        if latest_result.extraction_warnings:
            with st.expander(
                f"Extraction warnings ({len(latest_result.extraction_warnings)})",
                expanded=False,
            ):
                for w in latest_result.extraction_warnings:
                    st.warning(w)

        if latest_result.suspicious_instructions:
            st.warning(
                f"Detected {len(latest_result.suspicious_instructions)} suspicious AI-directed "
                "instruction(s) in tender text (ignored as instructions).",
                icon=":material/security:",
            )
            for sec in latest_result.suspicious_instructions:
                st.text(f"Page {sec.source_page}: {sec.explanation}")

        if latest_result.contradictions:
            with st.expander(
                f"Contradictions requiring clarification ({len(latest_result.contradictions)})",
                expanded=True,
            ):
                for c in latest_result.contradictions:
                    st.text(
                        f"- {c.requirement_id_a} (p.{c.source_page_a}) vs "
                        f"{c.requirement_id_b} (p.{c.source_page_b}): {c.explanation}"
                    )

    if latest_reqs:
        st.subheader(f"Saved compliance matrix ({len(latest_reqs)} requirements)")
        df = pd.DataFrame(
            [
                {
                    "ID": r.requirement_id,
                    "Priority": r.priority,
                    "Page": r.source_page,
                    "Category": r.category or "-",
                    "Status": r.status,
                    "Clarification": "Yes" if r.clarification_required else "No",
                    "Requirement": r.text,
                }
                for r in latest_reqs
            ]
        )
        st.dataframe(df, hide_index=True, alt="Saved compliance matrix preview")


render_page()
