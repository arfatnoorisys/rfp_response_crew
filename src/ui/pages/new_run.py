"""New Tender entry point: upload a new tender PDF or select an existing one and start analysis."""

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
    LANGUAGE_OPTIONS,
    format_language,
    format_ui_error,
    get_cached_settings,
    get_oidc_claims,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
    try_get_pipeline,
)
from src.ui.upload_helpers import build_upload_metadata

_WORKSPACE_PAGE = Path(__file__).resolve().parent / "tender_analysis.py"


def render_page() -> None:
    """Render the New Tender launcher page."""
    st.caption("Upload a new tender PDF or select an existing tender document to start analysis.")

    settings = get_cached_settings()
    auth_actor = require_production_auth(settings, resource_label="New Tender")
    if not is_database_configured(settings):
        st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
        st.stop()
        return

    mode = st.segmented_control(
        "Tender source",
        options=["upload", "existing"],
        default="upload",
        format_func=lambda m: "Upload new tender PDF" if m == "upload" else "Use existing tender",
        key="new_tender_mode",
    )

    if mode == "upload":
        pipeline, storage_err = try_get_pipeline(settings)
        if pipeline is None:
            st.warning(f"Document storage unavailable: {storage_err}")
        else:
            with st.container(border=True):
                uploaded_file = st.file_uploader(
                    "Tender PDF document",
                    type=["pdf"],
                    key="new_tender_file_uploader",
                )
                c1, c2 = st.columns(2)
                tender_title = c1.text_input(
                    "Tender title (optional)",
                    placeholder="Defaults to filename if left blank",
                    key="new_tender_title_input",
                )
                tender_lang = c2.selectbox(
                    "Tender language",
                    options=LANGUAGE_OPTIONS,
                    format_func=format_language,
                    key="new_tender_lang_select",
                )
                run_name = st.text_input(
                    "Analysis run name (optional)",
                    placeholder="e.g., Q4 Banking RFP — Initial Pass",
                    key="new_tender_upload_run_name",
                ).strip()

                if st.button(
                    "Upload & Start Analysis",
                    type="primary",
                    icon=":material/play_arrow:",
                    disabled=uploaded_file is None,
                    key="new_tender_upload_start_btn",
                ):
                    try:
                        assert uploaded_file is not None
                        metadata = build_upload_metadata(
                            "Tender PDFs",
                            filename=uploaded_file.name,
                            file_count=1,
                            optional_title=tender_title,
                            language=tender_lang,  # type: ignore[arg-type]
                        )
                        storage = S3Storage(settings)
                        router = ProviderRouter.from_settings(settings)
                        with st.spinner("Uploading tender and extracting requirements..."):
                            with session_scope() as session:
                                doc = pipeline.upload_and_process(
                                    session,
                                    filename=uploaded_file.name,
                                    data=uploaded_file.getvalue(),
                                    metadata=metadata,
                                    mime_type=uploaded_file.type,
                                    actor=auth_actor,
                                    oidc_claims=get_oidc_claims(),
                                )
                                outcome = run_phase5_analysis(
                                    session,
                                    storage=storage,
                                    router=router,
                                    tender_document_id=doc.id,
                                    run_name=run_name or None,
                                    actor=auth_actor,
                                    settings=settings,
                                )
                        st.switch_page(
                            str(_WORKSPACE_PAGE),
                            query_params={"run_id": str(outcome.run_id), "section": "checkpoint_1"},
                        )
                    except Exception as exc:
                        st.error(f"Could not start analysis: {format_ui_error(exc)}")
        return

    tenders = run_db_or_stop(lambda s: list_tenders(s, actor=auth_actor, settings=settings)) or []
    if not tenders:
        st.info("No existing tender documents found. Upload a tender PDF above to get started.")
        return

    with st.container(border=True):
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
                with st.spinner("Reading tender PDF and extracting requirements..."):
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
