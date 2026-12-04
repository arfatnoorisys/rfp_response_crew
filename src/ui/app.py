"""Streamlit multipage workspace for RFP Response Crew (Phase 4 Knowledge Library)."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from src.main import get_app_status
from src.ui.context import get_cached_settings, require_production_auth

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
                    _PAGES_DIR / "new_run.py",
                    title="New run",
                    icon=":material/add_circle:",
                    url_path="new_run",
                ),
                st.Page(
                    _PAGES_DIR / "tender_analysis.py",
                    title="Tender Analysis Workspace",
                    icon=":material/workspaces:",
                    url_path="tender_analysis",
                ),
                st.Page(
                    _PAGES_DIR / "run_history.py",
                    title="Run history",
                    icon=":material/history:",
                    url_path="run_history",
                ),
                # Backward-compatible hidden routes redirecting into the unified workspace
                st.Page(
                    _PAGES_DIR / "checkpoint_1.py",
                    title="Checkpoint 1 redirect",
                    url_path="checkpoint_1",
                    visibility="hidden",
                ),
                st.Page(
                    _PAGES_DIR / "research_and_estimation.py",
                    title="Research and estimation redirect",
                    url_path="research_and_estimation",
                    visibility="hidden",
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
    require_production_auth(get_cached_settings(), resource_label=status.app_name)
    st.title(page.title, icon=page.icon)
    page.run()
