"""Page 3: Document Management (search, preview, approve, archive, reprocess, version)."""

from __future__ import annotations

from uuid import UUID

import pandas as pd
import streamlit as st

from src.database.session import session_scope
from src.schemas.knowledge import ALLOWED_FORMATS_BY_CATEGORY
from src.services.library_queries import list_documents
from src.ui.context import (
    format_language,
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
    try_get_pipeline,
)

st.caption(
    "Inspect metadata, preview extracted pages, approve/archive documents, or upload new versions."
)

settings = get_cached_settings()
auth_actor = require_production_auth(settings, resource_label="Document management")
if not is_database_configured(settings):
    st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
    st.stop()

pipeline, storage_err = try_get_pipeline(settings)

search_query = st.text_input("Search by title or filename", key="mgmt_search")
docs = run_db_or_stop(
    lambda s: list_documents(
        s,
        search_text=search_query,
        include_benchmarks=False,
        limit=200,
        actor=auth_actor,
        settings=settings,
    )
)

if not docs:
    st.info("No documents found.")
    st.stop()

df = pd.DataFrame(
    [
        {
            "ID": str(d.id),
            "Title": d.title,
            "Category": d.document_type,
            "Classification": d.data_classification,
            "Format": d.file_format,
            "Language": format_language(d.language),
            "Source": d.source_type or "-",
            "Version": d.version,
            "Uploaded": d.created_at.strftime("%d/%m/%Y"),
            "Processing": d.ingestion_status,
            "Approval": d.approval_status,
        }
        for d in docs
    ]
)
st.dataframe(
    df,
    hide_index=True,
    column_config={"ID": None},
    alt="Knowledge library documents table",
)

doc_options = {
    str(d.id): f"{d.title} (v{d.version} · {d.document_type} · {d.ingestion_status})" for d in docs
}
selected_id_str = st.selectbox(
    "Select a document to manage",
    options=list(doc_options.keys()),
    format_func=lambda k: doc_options.get(k, k),
    key="mgmt_selected_doc",
)

if selected_id_str:
    selected_id = UUID(selected_id_str)
    doc = next((d for d in docs if d.id == selected_id), None)
    if doc is None:
        st.stop()

    with st.container(border=True):
        st.subheader(doc.title)
        m1, m2, m3, m4 = st.columns(4)
        m1.write(f"**Category:** `{doc.document_type}`")
        m2.write(f"**Classification:** `{doc.data_classification}`")
        m3.write(f"**Processing:** `{doc.ingestion_status}`")
        m4.write(f"**Approval:** `{doc.approval_status}`")

        if doc.source_url:
            st.write(f"**Source URL:** {doc.source_url}")
        if doc.processing_error:
            st.warning(f"Processing note: {doc.processing_error}")

        b1, b2, b3, b4, b5 = st.columns(5)
        for btn_col, label, new_status in (
            (b1, "Approve", "approved"),
            (b2, "Reject", "rejected"),
            (b3, "Archive", "archived"),
        ):
            if btn_col.button(label, key=f"{new_status}_{selected_id}", width="stretch"):
                if pipeline is None:
                    st.error(f"Storage unavailable: {storage_err}")
                else:
                    try:
                        with session_scope() as session:
                            pipeline.set_approval_status(session, selected_id, new_status)
                        st.rerun()
                    except Exception as exc:
                        st.error(format_ui_error(exc))

        if b4.button("Reprocess / Retry", key=f"reprocess_{selected_id}", width="stretch"):
            if pipeline is None:
                st.error(f"Storage unavailable: {storage_err}")
            else:
                try:
                    with st.spinner("Reprocessing and indexing document..."):
                        with session_scope() as session:
                            pipeline.reprocess_document(session, selected_id)
                    st.rerun()
                except Exception as exc:
                    st.error(format_ui_error(exc))

        if pipeline is not None:
            dl_cache_key = f"dl_cache_{selected_id}_{doc.content_hash}"
            cached_dl = st.session_state.get(dl_cache_key)
            if cached_dl is not None:
                orig_name, orig_bytes = cached_dl
                b5.download_button(
                    "Download",
                    data=orig_bytes,
                    file_name=orig_name,
                    key=f"dl_{selected_id}",
                    width="stretch",
                )
            elif b5.button("Prepare download", key=f"prep_dl_{selected_id}", width="stretch"):
                try:
                    with st.spinner("Fetching file from storage..."):
                        with session_scope() as session:
                            st.session_state[dl_cache_key] = pipeline.download_original(
                                session, selected_id
                            )
                    st.rerun()
                except Exception as exc:
                    b5.caption(f"Download unavailable: {format_ui_error(exc)}")

    ext_meta = doc.extraction_metadata or {}
    pages = ext_meta.get("pages", [])
    with st.expander("Preview extracted content & page diagnostics", expanded=False):
        if ext_meta.get("warnings"):
            st.warning("\n".join(str(w) for w in ext_meta["warnings"]))
        if pages:
            for p in pages[:25]:
                st.markdown(f"**Page {p.get('page_number')}** (`{p.get('status')}`)")
                st.text(p.get("text", "") or "[Empty page]")
        else:
            st.info("No extracted content recorded yet.")

    with st.expander("Upload new version", expanded=False):
        allowed_ver_types = sorted(
            ALLOWED_FORMATS_BY_CATEGORY.get(
                doc.document_type, frozenset({"pdf", "md", "docx", "csv", "xlsx"})
            )
        )
        with st.form(f"version_form_{selected_id}", enter_to_submit=False):
            new_file = st.file_uploader("New version file", type=allowed_ver_types)
            ver_submit = st.form_submit_button("Upload new version")
        if ver_submit:
            if new_file is None:
                st.error("Please select a file for the new version.")
            elif pipeline is None:
                st.error(f"Storage unavailable: {storage_err}")
            else:
                try:
                    with st.spinner("Uploading and indexing new version..."):
                        with session_scope() as session:
                            new_doc = pipeline.upload_new_version(
                                session,
                                selected_id,
                                filename=new_file.name,
                                data=new_file.getvalue(),
                                mime_type=new_file.type,
                            )
                    st.success(
                        f"Uploaded version {new_doc.version} (`{new_doc.ingestion_status}`)."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Version upload failed: {format_ui_error(exc)}")
