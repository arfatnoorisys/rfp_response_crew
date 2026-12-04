"""Retrieval Testing Interface (EN/FR semantic search with source attribution)."""

from __future__ import annotations

import streamlit as st

from src.database.session import session_scope
from src.ui.context import (
    format_language,
    format_ui_error,
    get_cached_settings,
    get_retrieval_service,
    is_database_configured,
    require_production_auth,
)
from src.ui.upload_helpers import language_filter_label

st.caption(
    "Test bilingual semantic retrieval over production and synthetic knowledge. "
    "Benchmark and tender documents are strictly excluded."
)

settings = get_cached_settings()
auth_actor = require_production_auth(settings, resource_label="Retrieval testing")
if not is_database_configured(settings):
    st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
    st.stop()

SAMPLE_QUERIES = [
    "Find Noorisys experience in mobile payment applications.",
    "Find projects involving hospital management systems.",
    "Find relevant e-commerce development experience.",
    "Find logistics tracking platform experience.",
    "Trouver des références de projets dans le domaine des paiements mobiles.",
    "Rechercher des expériences dans le secteur de la santé.",
]

if "retrieval_query" not in st.session_state:
    st.session_state.retrieval_query = SAMPLE_QUERIES[0]

sample_choice = st.selectbox(
    "Sample queries (EN / FR)",
    options=["Custom"] + SAMPLE_QUERIES,
    key="sample_query_select",
)
if sample_choice != "Custom":
    st.session_state.retrieval_query = sample_choice

with st.form("retrieval_test_form", enter_to_submit=False):
    query = st.text_input("Natural-language query", key="retrieval_query")
    c1, c2, c3, c4 = st.columns(4)
    lang_choice = c1.selectbox(
        "Language filter",
        ["All", "en", "fr"],
        format_func=language_filter_label,
    )
    categories = c2.multiselect(
        "Document categories",
        options=["case_study", "proposal", "supporting_document"],
        default=["case_study", "proposal", "supporting_document"],
    )
    include_prod = c3.checkbox("Include production", value=True)
    include_synth = c3.checkbox("Include synthetic test data", value=True)
    top_k = c4.number_input("Results (top K)", min_value=1, max_value=20, value=5)
    run_search = st.form_submit_button(
        "Run semantic search", type="primary", icon=":material/search:"
    )

if run_search:
    if not query.strip():
        st.warning("Enter a search query first.")
    elif not categories:
        st.warning("Select at least one document category.")
    elif not include_prod and not include_synth:
        st.warning("Enable at least one data tier (production or synthetic).")
    else:
        service = get_retrieval_service(settings)
        try:
            with st.spinner("Embedding query and searching knowledge library..."):
                with session_scope() as session:
                    results = service.search(
                        session,
                        query,
                        language=None if lang_choice == "All" else lang_choice,  # type: ignore[arg-type]
                        categories=categories,
                        include_production=include_prod,
                        include_synthetic=include_synth,
                        approved_only=False,
                        top_k=int(top_k),
                        actor=auth_actor,
                        settings=settings,
                    )
            if not results:
                st.info("No matching passages found.")
            else:
                for item in results:
                    badge = (
                        "Verified Production Evidence"
                        if item.data_classification == "production"
                        else "Synthetic Test Data (Non-Evidence)"
                    )
                    with st.container(border=True):
                        st.markdown(
                            f"**{item.document_title}** · `{badge}` · "
                            f"Score: `{item.similarity_score:.4f}`"
                        )
                        page_label = (
                            f"p. {item.page_start}-{item.page_end}"
                            if item.page_start
                            and item.page_end
                            and item.page_start != item.page_end
                            else (f"p. {item.page_start}" if item.page_start else "N/A")
                        )
                        st.caption(
                            f"Category: `{item.document_type}` | "
                            f"Language: `{format_language(item.language)}` | "
                            f"Version: `v{item.document_version}` | Page: `{page_label}` | "
                            f"Section: `{item.section_heading or 'N/A'}` | Chunk: `{item.chunk_id}`"
                        )
                        if item.source_url:
                            st.caption(f"Source URL: {item.source_url}")
                        st.write(item.content)
        except Exception as exc:
            st.error(f"Search failed: {format_ui_error(exc)}")
