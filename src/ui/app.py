"""Minimal Streamlit application bootstrap for RFP Response Crew."""

import streamlit as st

from src.main import get_app_status

_CUSTOM_CSS = """
<style>
    .stApp {
        background-color: #F8FAFC;
        color: #0F172A;
    }
    .block-container {
        max-width: 820px;
        padding-top: 3rem;
        padding-bottom: 3rem;
    }
    .rfp-header {
        border-bottom: 1px solid #CBD5E1;
        padding-bottom: 1.25rem;
        margin-bottom: 1.75rem;
    }
    .rfp-title {
        font-size: 2rem;
        font-weight: 600;
        color: #0F172A;
        letter-spacing: -0.02em;
        margin: 0 0 0.5rem 0;
    }
    .rfp-subtitle {
        font-size: 1.05rem;
        line-height: 1.6;
        color: #334155;
        max-width: 66ch;
        margin: 0;
    }
    .rfp-status-bar {
        display: inline-flex;
        align-items: center;
        gap: 0.5rem;
        background-color: #ECFDF5;
        color: #065F46;
        border: 1px solid #A7F3D0;
        border-radius: 6px;
        padding: 0.45rem 0.85rem;
        font-size: 0.9rem;
        font-weight: 500;
        margin-bottom: 1.5rem;
    }
    .rfp-panel {
        background-color: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-radius: 8px;
        padding: 1.25rem 1.5rem;
        margin-bottom: 1.25rem;
    }
    .rfp-panel h2 {
        font-size: 1rem;
        font-weight: 600;
        color: #1E3A5F;
        margin: 0 0 0.75rem 0;
    }
    .rfp-kv-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
        gap: 1rem;
    }
    .rfp-kv-label {
        font-size: 0.82rem;
        color: #64748B;
        margin-bottom: 0.2rem;
    }
    .rfp-kv-value {
        font-size: 0.98rem;
        font-weight: 600;
        color: #0F172A;
    }
    .rfp-note {
        font-size: 0.92rem;
        line-height: 1.55;
        color: #475569;
        margin: 0;
    }
</style>
"""


def render_app() -> None:
    """Render the Phase 1 foundation status interface."""
    status = get_app_status()

    st.set_page_config(
        page_title=status.app_name,
        layout="centered",
        initial_sidebar_state="collapsed",
    )
    st.markdown(_CUSTOM_CSS, unsafe_allow_html=True)

    st.markdown(
        f"""
        <div class="rfp-header">
            <h1 class="rfp-title">{status.app_name}</h1>
            <p class="rfp-subtitle">
                Proposal management workspace for Noorisys. Transforms government, banking,
                and enterprise tender documents into verified first-draft proposals.
            </p>
        </div>
        <div class="rfp-status-bar">
            <span>Phase 1 project foundation ready</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.markdown(
        f"""
        <div class="rfp-panel">
            <h2>Runtime Configuration</h2>
            <div class="rfp-kv-grid">
                <div>
                    <div class="rfp-kv-label">Environment</div>
                    <div class="rfp-kv-value">{status.environment}</div>
                </div>
                <div>
                    <div class="rfp-kv-label">Version</div>
                    <div class="rfp-kv-value">{status.version}</div>
                </div>
                <div>
                    <div class="rfp-kv-label">Debug mode</div>
                    <div class="rfp-kv-value">{"Enabled" if status.debug else "Disabled"}</div>
                </div>
                <div>
                    <div class="rfp-kv-label">Log level</div>
                    <div class="rfp-kv-value">{status.log_level}</div>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.markdown(
        """
        <div class="rfp-panel">
            <h2>Foundation Scope</h2>
            <p class="rfp-note">
                Core configuration and application bootstrap are active without external API
                or database credentials. AI agents, LangGraph orchestration, vector search,
                document ingestion, and Word export will be introduced in subsequent phases.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )
