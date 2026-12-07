"""Streamlit multipage workspace for RFP Response Crew."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from src.main import get_app_status
from src.ui.context import (
    get_cached_settings,
    has_admin_or_evaluator_access,
    render_dev_auth_sidebar,
    require_production_auth,
)

_PAGES_DIR = Path(__file__).resolve().parent / "pages"


def render_app() -> None:
    """Configure multipage navigation and render the selected page."""
    status = get_app_status()
    st.set_page_config(
        page_title=status.app_name,
        page_icon=":material/description:",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    settings = get_cached_settings()
    pages: dict[str, list[st.Page]] = {
        "Workspace": [
            st.Page(
                _PAGES_DIR / "workspace_dashboard.py",
                title="Dashboard",
                icon=":material/dashboard:",
                url_path="dashboard",
                default=True,
            ),
            st.Page(
                _PAGES_DIR / "new_run.py",
                title="New Tender",
                icon=":material/add_circle:",
                url_path="new_run",
            ),
            st.Page(
                _PAGES_DIR / "tender_analysis.py",
                title="Active Tenders",
                icon=":material/workspaces:",
                url_path="tender_analysis",
            ),
            st.Page(
                _PAGES_DIR / "run_history.py",
                title="Run History",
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
        "Knowledge Library": [
            st.Page(
                _PAGES_DIR / "dashboard.py",
                title="Library Overview",
                icon=":material/library_books:",
                url_path="library_overview",
            ),
            st.Page(
                _PAGES_DIR / "manage_documents.py",
                title="Documents",
                icon=":material/folder_managed:",
            ),
            st.Page(
                _PAGES_DIR / "upload.py",
                title="Upload Documents",
                icon=":material/upload_file:",
            ),
            st.Page(
                _PAGES_DIR / "retrieval_test.py",
                title="Retrieval Testing",
                icon=":material/search:",
            ),
        ],
        "Business Configuration": [
            st.Page(
                _PAGES_DIR / "rate_cards.py",
                title="Rate Cards",
                icon=":material/payments:",
            ),
            st.Page(
                _PAGES_DIR / "estimation_templates.py",
                title="Estimation Templates",
                icon=":material/calculate:",
            ),
            st.Page(
                _PAGES_DIR / "proposal_templates.py",
                title="Proposal Templates",
                icon=":material/description:",
            ),
        ],
    }

    if has_admin_or_evaluator_access(settings):
        pages["Administration"] = [
            st.Page(
                _PAGES_DIR / "benchmarks.py",
                title="Benchmark Management",
                icon=":material/lock:",
            ),
            st.Page(
                _PAGES_DIR / "diagnostics.py",
                title="System Diagnostics",
                icon=":material/monitoring:",
            ),
        ]

    page = st.navigation(pages, position="sidebar")

    st.sidebar.caption(f"{status.app_name} · v{status.version}")
    render_dev_auth_sidebar(settings)
    require_production_auth(settings, resource_label=status.app_name)
    st.title(page.title, icon=page.icon)
    page.run()
