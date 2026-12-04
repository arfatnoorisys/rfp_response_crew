"""New Run entry point: select a tender PDF and start a new LangGraph workflow run."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import streamlit as st

from src.agents.supervisor import run_phase5_analysis
from src.database.session import session_scope
from src.providers.router import ProviderRouter
from src.services.library_queries import list_tenders
from src.storage.s3 import S3Storage
from src.ui.context import (
    format_language,
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
)

_WORKSPACE_PAGE = Path(__file__).resolve().parent / "tender_analysis.py"


def render_page() -> None:
    """Render the New Run launcher page."""
    st.caption(
        "Start a new RFP processing run from an uploaded tender PDF and open it in the "
        "Tender Analysis Workspace."
    )

    settings = get_cached_settings()
    auth_actor = require_production_auth(settings, resource_label="New tender run")
    if not is_database_configured(settings):
        st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
        st.stop()
        return

    tenders = run_db_or_stop(lambda s: list_tenders(s, actor=auth_actor, settings=settings)) or []
    if not tenders:
        st.info("No tender documents found. Upload a tender PDF in Document upload first.")
        if st.button("Go to Document upload", icon=":material/upload_file:"):
            st.switch_page(Path(__file__).resolve().parent / "upload.py")
        st.stop()
        return

    tender_map = {t.id: f"{t.title} ({format_language(t.language)})" for t in tenders}
    selected_tid = st.selectbox(
        "Select tender document",
        options=[str(t.id) for t in tenders],
        format_func=lambda tid: tender_map.get(UUID(tid), tid),
        key="new_run_tender_select",
    )
    run_name = st.text_input(
        "Run name (optional)",
        placeholder="e.g., Q4 Banking RFP — Initial Pass",
        key="new_run_name_input",
    ).strip()

    if st.button("Start new analysis run", type="primary", icon=":material/play_arrow:"):
        try:
            storage = S3Storage(settings)
            router = ProviderRouter.from_settings(settings)
            with st.spinner("Extracting PDF pages and running Requirements Analyst..."):
                with session_scope() as session:
                    outcome = run_phase5_analysis(
                        session,
                        storage=storage,
                        router=router,
                        tender_document_id=UUID(selected_tid),
                        run_name=run_name or None,
                        actor=auth_actor,
                        settings=settings,
                    )
            st.switch_page(
                str(_WORKSPACE_PAGE),
                query_params={"run_id": str(outcome.run_id), "section": "checkpoint_1"},
            )
        except Exception as exc:
            st.error(f"Could not start run: {format_ui_error(exc)}")


render_page()
