"""Page 2: Context-aware Document Upload workflow."""

from __future__ import annotations

import streamlit as st

from src.database.session import session_scope
from src.schemas.knowledge import LanguageCode
from src.services.document_pipeline import DuplicateDocumentError
from src.services.file_validation import FileValidationError
from src.services.library_queries import list_tenders
from src.ui.context import (
    LANGUAGE_OPTIONS,
    format_language,
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
    try_get_pipeline,
)
from src.ui.upload_helpers import UPLOAD_WORKFLOWS, build_upload_metadata

st.caption("Select a document category to upload and index files with minimal required metadata.")

settings = get_cached_settings()
auth_actor = require_production_auth(settings, resource_label="Document upload")
if not is_database_configured(settings):
    st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
    st.stop()

pipeline, storage_err = try_get_pipeline(settings)
if pipeline is None:
    st.warning(f"S3 storage is not configured: {storage_err}", icon=":material/cloud_off:")
    st.stop()

workflow_name = st.selectbox(
    "Document category",
    options=list(UPLOAD_WORKFLOWS.keys()),
    index=2,
    key="upload_workflow",
)
spec = UPLOAD_WORKFLOWS[workflow_name]
st.info(spec.help_text, icon=":material/info:")

tenders: list[tuple[str, str, LanguageCode]] = []
if spec.require_associated_tender:
    tenders = run_db_or_stop(
        lambda s: [
            (str(t.id), f"{t.title} ({format_language(t.language)})", t.language)  # type: ignore[misc]
            for t in list_tenders(s, actor=auth_actor, settings=settings)
        ]
    )
    if not tenders:
        st.warning("Upload a tender PDF first before uploading benchmark files.")

uploaded_files = st.file_uploader(
    "Select file(s)",
    type=list(spec.allowed_extensions),
    accept_multiple_files=spec.allow_multiple,
    key=f"upload_files_{spec.document_type}",
)
files_list = (
    list(uploaded_files)
    if isinstance(uploaded_files, list)
    else ([uploaded_files] if uploaded_files is not None else [])
)

if files_list:
    st.caption("Selected: " + ", ".join(f"`{f.name}`" for f in files_list))

with st.form("document_upload_form", enter_to_submit=False):
    optional_title: str | None = None
    if len(files_list) <= 1:
        optional_title = st.text_input(
            "Document title (optional)",
            placeholder="Defaults to filename if left blank",
        )

    language: LanguageCode = "en"
    if spec.show_language:
        language = st.selectbox(
            "Language",
            options=LANGUAGE_OPTIONS,
            format_func=format_language,
        )  # type: ignore[assignment]

    source_url: str | None = None
    if spec.show_source_url:
        url_label = "Source URL *" if spec.require_source_url else "Source URL (optional)"
        source_url = st.text_input(
            url_label,
            placeholder="https://noorisys.com/...",
        )

    associated_tender_id: str | None = None
    if spec.require_associated_tender and tenders:
        tender_labels = {tid: label for tid, label, _ in tenders}
        associated_tender_id = st.selectbox(
            "Select the associated tender",
            options=[tid for tid, _, _ in tenders],
            format_func=lambda tid: tender_labels.get(tid, tid),
        )

    client_or_project: str | None = None
    industry: str | None = None
    description: str | None = None
    if spec.show_additional_details:
        with st.expander("Additional details (optional)", expanded=False):
            c1, c2 = st.columns(2)
            client_or_project = c1.text_input("Client or project name")
            industry = c2.text_input("Industry", placeholder="e.g. Fintech, Healthcare, GovTech")
            description = st.text_area("Description", height=70)

    submitted = st.form_submit_button(
        "Upload and process",
        type="primary",
        icon=":material/upload:",
        disabled=spec.require_associated_tender and not tenders,
    )

if submitted:
    if not files_list:
        st.error("Please select at least one file to upload.")
    else:
        effective_lang = language
        if spec.require_associated_tender and associated_tender_id:
            effective_lang = next(
                (lang for tid, _, lang in tenders if tid == associated_tender_id),
                "en",
            )

        success_count = 0
        error_count = 0
        with st.status(f"Processing {len(files_list)} file(s)...", expanded=True) as status_box:
            progress = st.progress(0, text="Starting upload...")
            for idx, file_obj in enumerate(files_list, start=1):
                progress.progress(
                    (idx - 1) / len(files_list),
                    text=f"Uploading and indexing {file_obj.name} ({idx}/{len(files_list)})...",
                )
                try:
                    payload = build_upload_metadata(
                        workflow_name,
                        filename=file_obj.name,
                        file_count=len(files_list),
                        optional_title=optional_title,
                        language=effective_lang,
                        source_url=source_url,
                        client_or_project_name=client_or_project,
                        industry=industry,
                        description=description,
                        associated_tender_id=associated_tender_id,
                    )
                    with session_scope() as session:
                        doc = pipeline.upload_and_process(
                            session,
                            filename=file_obj.name,
                            data=file_obj.getvalue(),
                            metadata=payload,
                            mime_type=file_obj.type,
                            actor=auth_actor,
                        )
                        status = doc.ingestion_status
                        err = doc.processing_error
                        doc_title = doc.title

                    if status == "indexed":
                        success_count += 1
                        st.success(f"Uploaded and indexed **{doc_title}** (`{status}`).")
                    elif status == "needs_review":
                        success_count += 1
                        st.warning(
                            f"Uploaded **{doc_title}** — requires manual review: "
                            f"{err or 'check pages'}"
                        )
                    else:
                        error_count += 1
                        st.error(
                            f"Uploaded **{doc_title}**, but processing status is `{status}`: {err}"
                        )
                except (FileValidationError, DuplicateDocumentError, ValueError) as exc:
                    error_count += 1
                    st.error(f"**{file_obj.name}**: {exc}")
                except Exception as exc:
                    error_count += 1
                    st.error(
                        f"Unexpected error uploading **{file_obj.name}**: {format_ui_error(exc)}"
                    )
                progress.progress(idx / len(files_list))

            final_state = "error" if error_count and not success_count else "complete"
            status_box.update(
                label=f"Finished: {success_count} succeeded, {error_count} failed.",
                state=final_state,
            )
