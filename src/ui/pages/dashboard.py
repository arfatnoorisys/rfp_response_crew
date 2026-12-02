"""Page 1: Knowledge Library Dashboard."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from src.services.library_queries import get_dashboard_stats, list_documents
from src.ui.context import (
    DATE_FORMAT,
    format_language,
    get_cached_settings,
    is_database_configured,
    run_db_or_stop,
)
from src.ui.upload_helpers import language_filter_label

st.caption("Operational overview of uploaded tenders, company knowledge, and indexing health.")

settings = get_cached_settings()
if not is_database_configured(settings):
    st.warning(
        "Database is not configured (`DATABASE_URL` is missing). Configure `.env` to view live "
        "library statistics.",
        icon=":material/database:",
    )
    st.stop()

stats, all_docs = run_db_or_stop(
    lambda s: (get_dashboard_stats(s), list_documents(s, include_benchmarks=False, limit=200))
)

with st.container(border=True):
    st.subheader("Library summary")
    r1c1, r1c2, r1c3, r1c4 = st.columns(4)
    r1c1.metric("Total documents", stats.total_documents)
    r1c2.metric("Approved production", stats.approved_production_documents)
    r1c3.metric("Synthetic test", stats.synthetic_test_documents)
    r1c4.metric("Tender test", stats.tender_test_documents)

    r2c1, r2c2, r2c3, r2c4 = st.columns(4)
    r2c1.metric("Awaiting review", stats.awaiting_review_documents)
    r2c2.metric("Indexed", stats.indexed_documents)
    r2c3.metric("Failed", stats.failed_documents)
    r2c4.metric("Indexed chunks", stats.total_indexed_chunks)

st.info(
    f"Embedding model: `{settings.embedding_model}` | "
    f"Dimensions: `{settings.embedding_dimensions}` | "
    f"Chunk size: `{settings.chunk_size_chars}` chars (overlap `{settings.chunk_overlap_chars}`)",
    icon=":material/hub:",
)

with st.container(border=True):
    st.subheader("Filter library documents")
    fc1, fc2, fc3, fc4, fc5 = st.columns(5)
    cat_filter = fc1.selectbox(
        "Category",
        ["All", "tender", "proposal", "case_study", "supporting_document"],
        key="dash_cat",
    )
    lang_filter = fc2.selectbox(
        "Language",
        ["All", "en", "fr"],
        format_func=language_filter_label,
        key="dash_lang",
    )
    status_filter = fc3.selectbox(
        "Processing status",
        [
            "All",
            "uploaded",
            "needs_review",
            "indexed",
            "failed",
            "archived",
        ],
        key="dash_status",
    )
    source_filter = fc4.text_input("Source type", key="dash_source", placeholder="e.g. website")
    date_filter = fc5.date_input(
        "Uploaded on or after",
        value=None,
        format=DATE_FORMAT,
        key="dash_date",
    )

    filtered = [
        d
        for d in all_docs
        if (cat_filter == "All" or d.document_type == cat_filter)
        and (lang_filter == "All" or d.language == lang_filter)
        and (status_filter == "All" or d.ingestion_status == status_filter)
        and (
            not source_filter.strip()
            or (d.source_type or "").lower() == source_filter.strip().lower()
        )
        and (date_filter is None or d.created_at.date() >= date_filter)
    ]

    if filtered:
        df = pd.DataFrame(
            [
                {
                    "Title": d.title,
                    "Category": d.document_type,
                    "Classification": d.data_classification,
                    "Language": format_language(d.language),
                    "Source": d.source_type or "-",
                    "Status": d.ingestion_status,
                    "Approval": d.approval_status,
                    "Uploaded": d.created_at.strftime("%d/%m/%Y %H:%M"),
                }
                for d in filtered[:50]
            ]
        )
        st.dataframe(df, hide_index=True, alt="Filtered knowledge library documents")
    else:
        st.info("No documents match the selected filters.")

failed_docs = [d for d in all_docs if d.ingestion_status in {"failed", "needs_review"}]
if failed_docs:
    with st.container(border=True):
        st.subheader("Processing failures & manual review required")
        fail_df = pd.DataFrame(
            [
                {
                    "Title": d.title,
                    "Status": d.ingestion_status,
                    "Error / Warning": d.processing_error or "Check extraction metadata",
                    "Uploaded": d.created_at.strftime("%d/%m/%Y %H:%M"),
                }
                for d in failed_docs
            ]
        )
        st.dataframe(fail_df, hide_index=True, alt="Documents with processing failures or warnings")
