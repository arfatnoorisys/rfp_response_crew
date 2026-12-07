"""Reusable, non-truncating native Streamlit card helpers."""

from __future__ import annotations

from typing import Literal

import streamlit as st


def render_info_card(
    label: str,
    value: str,
    *,
    secondary: str | None = None,
    help_text: str | None = None,
    height: Literal["content", "stretch"] | int = "stretch",
) -> None:
    """Render a bordered KPI/detail card that wraps text cleanly without ellipsis truncation."""
    with st.container(border=True, height=height):
        st.caption(label, help=help_text)
        st.markdown(f"**{value}**")
        if secondary:
            st.caption(secondary)
