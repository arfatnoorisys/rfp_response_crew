"""Streamlit multipage workspace for RFP Response Crew (Phase 4 Knowledge Library)."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from src.main import get_app_status

_PAGES_DIR = Path(__file__).resolve().parent / "pages"


def render_app() -> None:
    """Configure multipage navigation and render the selected page."""
    status = get_app_status()
    st.set_page_config(
        page_title=status.app_name,
        layout="wide",
        initial_sidebar_state="expanded",
    )

    page = st.navigation(
        {
            "Knowledge Library": [
                st.Page(
                    _PAGES_DIR / "dashboard.py",
                    title="Knowledge library dashboard",
                    icon=":material/dashboard:",
                    default=True,
                ),
                st.Page(
                    _PAGES_DIR / "upload.py",
                    title="Document upload",
                    icon=":material/upload_file:",
                ),
                st.Page(
                    _PAGES_DIR / "manage_documents.py",
                    title="Document management",
                    icon=":material/folder_managed:",
                ),
                st.Page(
                    _PAGES_DIR / "retrieval_test.py",
                    title="Retrieval testing",
                    icon=":material/search:",
                ),
            ],
            "Tender Analysis": [
                st.Page(
                    _PAGES_DIR / "tender_analysis.py",
                    title="Tender requirements analysis",
                    icon=":material/fact_check:",
                ),
            ],
            "Business Configuration": [
                st.Page(
                    _PAGES_DIR / "rate_cards.py",
                    title="Rate card management",
                    icon=":material/payments:",
                ),
                st.Page(
                    _PAGES_DIR / "estimation_templates.py",
                    title="Estimation templates",
                    icon=":material/calculate:",
                ),
                st.Page(
                    _PAGES_DIR / "proposal_templates.py",
                    title="Proposal templates",
                    icon=":material/description:",
                ),
            ],
            "Evaluation Admin": [
                st.Page(
                    _PAGES_DIR / "benchmarks.py",
                    title="Benchmark management",
                    icon=":material/lock:",
                ),
            ],
        },
        position="sidebar",
    )

    st.sidebar.caption(f"{status.app_name} · v{status.version} ({status.environment})")
    st.title(page.title, icon=page.icon)
    page.run()
