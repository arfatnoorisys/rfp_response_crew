"""Page 7: Protected Administrative Benchmark Management."""

from __future__ import annotations

from uuid import UUID

import pandas as pd
import streamlit as st

from src.database.session import session_scope
from src.services.library_queries import list_benchmarks, list_tenders
from src.ui.context import (
    format_language,
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    run_db_or_stop,
    try_get_pipeline,
)
from src.ui.upload_helpers import build_upload_metadata

st.warning(
    "Confidential Evaluation Area: Benchmark answer keys and tech lead estimates are strictly "
    "isolated from all knowledge-library retrieval indexes and proposal agents.",
    icon=":material/lock:",
)

settings = get_cached_settings()
user_logged_in = getattr(getattr(st, "user", None), "is_logged_in", None)
if user_logged_in is False:
    st.info("Sign in to access confidential benchmark datasets.")
    if hasattr(st, "login"):
        st.button("Sign in", on_click=st.login, type="primary")
    st.stop()
elif settings.is_production and user_logged_in is not True:
    st.error(
        "Benchmark Management requires authentication in production. Configure Streamlit OIDC "
        "before enabling access.",
        icon=":material/lock:",
    )
    st.stop()

if not is_database_configured(settings):
    st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
    st.stop()

pipeline, storage_err = try_get_pipeline(settings)
tenders, benchmarks = run_db_or_stop(lambda s: (list_tenders(s), list_benchmarks(s)))
tender_map = {t.id: f"{t.title} ({format_language(t.language)})" for t in tenders}
tender_lang_map = {t.id: t.language for t in tenders}

with st.container(border=True):
    st.subheader("Upload benchmark dataset")
    if not tenders:
        st.info("Upload tender PDFs first so benchmark files can be linked to their tender.")
    elif pipeline is None:
        st.warning(f"S3 storage unavailable: {storage_err}")
    else:
        with st.form("benchmark_upload_form", enter_to_submit=False):
            c1, c2 = st.columns(2)
            b_type = c1.selectbox("Benchmark type", ["answer_key", "tech_lead_estimate"])
            tender_id_str = c2.selectbox(
                "Select the associated tender",
                options=[str(t.id) for t in tenders],
                format_func=lambda tid: tender_map.get(UUID(tid), tid),
            )
            title = st.text_input(
                "Document title (optional)",
                placeholder="Defaults to filename if left blank",
            )
            file_obj = st.file_uploader(
                "Benchmark file",
                type=["pdf", "md", "docx", "csv", "xlsx"],
            )
            submitted = st.form_submit_button("Upload benchmark", type="primary")

        if submitted:
            if file_obj is None:
                st.error("Please select a benchmark file to upload.")
            else:
                try:
                    tender_uuid = UUID(tender_id_str)
                    workflow_key = (
                        "Answer keys (Benchmark)"
                        if b_type == "answer_key"
                        else "Tech lead estimates (Benchmark)"
                    )
                    payload = build_upload_metadata(
                        workflow_key,
                        filename=file_obj.name,
                        file_count=1,
                        optional_title=title,
                        language=tender_lang_map.get(tender_uuid, "en"),  # type: ignore[arg-type]
                        associated_tender_id=tender_uuid,
                    )
                    with st.spinner("Uploading and storing benchmark dataset..."):
                        with session_scope() as session:
                            doc = pipeline.upload_and_process(
                                session,
                                filename=file_obj.name,
                                data=file_obj.getvalue(),
                                metadata=payload,
                                mime_type=file_obj.type,
                            )
                    st.success(
                        f"Stored confidential benchmark **{doc.title}** (isolated from search)."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Benchmark upload failed: {format_ui_error(exc)}")

if benchmarks:
    st.subheader("Registered benchmarks")
    df = pd.DataFrame(
        [
            {
                "Title": b.title,
                "Type": b.document_type,
                "Associated Tender": (
                    tender_map.get(b.associated_tender_id, "Unlinked")
                    if b.associated_tender_id
                    else "Unlinked"
                ),
                "Format": b.file_format,
                "Language": format_language(b.language),
                "Version": b.version,
                "Status": b.ingestion_status,
            }
            for b in benchmarks
        ]
    )
    st.dataframe(df, hide_index=True, alt="Confidential benchmark datasets")

    selected_id_str = st.selectbox(
        "Preview or download benchmark",
        options=[str(b.id) for b in benchmarks],
        format_func=lambda bid: next(
            (f"{b.title} (v{b.version})" for b in benchmarks if str(b.id) == bid),
            bid,
        ),
        key="bench_select",
    )
    if selected_id_str:
        b_doc = next((b for b in benchmarks if str(b.id) == selected_id_str), None)
        if b_doc is not None:
            if pipeline is not None:
                dl_cache_key = f"bench_dl_{b_doc.id}_{b_doc.content_hash}"
                cached_dl = st.session_state.get(dl_cache_key)
                if cached_dl is not None:
                    b_name, b_bytes = cached_dl
                    st.download_button("Download original", data=b_bytes, file_name=b_name)
                elif st.button("Prepare download", key=f"prep_bench_dl_{b_doc.id}"):
                    try:
                        with session_scope() as session:
                            st.session_state[dl_cache_key] = pipeline.download_original(
                                session, b_doc.id
                            )
                        st.rerun()
                    except Exception as exc:
                        st.caption(f"Download unavailable: {format_ui_error(exc)}")
            with st.expander("Preview extracted benchmark text", expanded=False):
                pages = (b_doc.extraction_metadata or {}).get("pages", [])
                for p in pages[:25]:
                    st.text(p.get("text", "") or "[Empty page]")
