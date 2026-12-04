"""Backward-compatibility redirect from /checkpoint_1 to the unified Tender Analysis Workspace."""

from __future__ import annotations

from pathlib import Path

import streamlit as st
from streamlit.runtime import exists as st_runtime_exists

_WORKSPACE_PAGE = Path(__file__).resolve().parent / "tender_analysis.py"


def build_redirect_params(
    current_params: dict[str, str] | object,
    *,
    section: str = "checkpoint_1",
) -> dict[str, str]:
    """Preserve run_id when redirecting legacy routes to the unified workspace."""
    params: dict[str, str] = {"section": section}
    run_id = current_params.get("run_id") if hasattr(current_params, "get") else None
    if run_id:
        params["run_id"] = str(run_id)
    return params


if st_runtime_exists():
    st.switch_page(str(_WORKSPACE_PAGE), query_params=build_redirect_params(st.query_params))
