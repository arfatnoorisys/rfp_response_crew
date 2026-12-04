"""Backward-compatibility redirect from /research_and_estimation to the unified workspace."""

from __future__ import annotations

from pathlib import Path

import streamlit as st
from streamlit.runtime import exists as st_runtime_exists

from src.ui.pages.checkpoint_1 import build_redirect_params

_WORKSPACE_PAGE = Path(__file__).resolve().parent / "tender_analysis.py"

if st_runtime_exists():
    st.switch_page(
        str(_WORKSPACE_PAGE),
        query_params=build_redirect_params(st.query_params, section="research_estimation"),
    )
