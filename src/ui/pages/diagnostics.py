"""Administration: System Diagnostics for authorized administrators and evaluators."""

from __future__ import annotations

import streamlit as st

from src.main import get_app_status
from src.providers.gemini import DEFAULT_GEMINI_MODEL
from src.services.auth_service import BENCHMARK_ROLES
from src.services.requirement_service import list_runs_for_user
from src.ui.context import (
    get_cached_settings,
    is_database_configured,
    require_role_auth,
    run_db_or_stop,
    try_get_storage,
)

st.caption("Technical health, integration readiness, and sanitized run diagnostics.")

settings = get_cached_settings()
auth_ctx, _ = require_role_auth(
    settings,
    allowed_roles=BENCHMARK_ROLES,
    resource_label="System Diagnostics",
)

status = get_app_status()
storage, storage_err = try_get_storage(settings)
db_ready = is_database_configured(settings)

with st.grid(4, min_column_width=180):
    st.metric("Environment", status.environment, border=True)
    st.metric("Database", "Configured" if db_ready else "Not configured", border=True)
    st.metric("Object storage (S3)", "Connected" if storage else "Unavailable", border=True)
    st.metric(
        "Langfuse tracing",
        "Configured" if settings.langfuse_base_url else "Not configured",
        border=True,
    )

if storage_err:
    st.warning(f"Storage check: {storage_err}", icon=":material/cloud_off:")

with st.container(border=True):
    st.subheader("AI & budget configuration")
    st.caption(
        f"Primary model: `{DEFAULT_GEMINI_MODEL}` · "
        f"Embedding model: `{settings.embedding_model}` ({settings.embedding_dimensions} dims) · "
        f"Max AI budget per run: `$3.00`"
    )

if db_ready:
    runs = (
        run_db_or_stop(
            lambda s: list_runs_for_user(s, created_by=auth_ctx.actor, settings=settings, limit=25)
        )
        or []
    )
    with st.container(border=True):
        st.subheader("Recent run execution summary")
        if not runs:
            st.info("No runs recorded.")
        else:
            rows = [
                {
                    "Run ID": str(r.id),
                    "Thread ID": r.langgraph_thread_id or "—",
                    "Status": r.status,
                    "Current step": r.current_step or "—",
                    "Cost (USD)": f"${r.total_cost_usd:.4f}",
                    "Trace ID": r.langfuse_trace_id or "—",
                }
                for r in runs
            ]
            st.dataframe(rows, width="stretch", hide_index=True, alt="Technical run diagnostics")
