"""Page 11: Phase 7 & 8 — Parallel Researcher & Estimator Progress and Inspection."""

from __future__ import annotations

from uuid import UUID

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from src.agents.supervisor import get_parallel_branch_duration_ms, run_phase8_parallel
from src.database.session import session_scope
from src.providers.cost_tracker import DEFAULT_RUN_BUDGET_USD, get_run_total_cost
from src.providers.router import ProviderRouter
from src.services.approval_service import get_checkpoint_1_approval
from src.services.estimation_service import load_estimate_result
from src.services.library_queries import list_tenders
from src.services.requirement_service import get_latest_run_for_tender
from src.services.retrieval import RetrievalService, load_research_result
from src.ui.context import (
    format_language,
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
)

_BRANCH_LABELS = {
    "pending": "Waiting",
    "running": "Running",
    "completed": "Completed",
    "failed": "Failed",
    "retry_required": "Retry required",
}


def _format_parallel_stage(
    *,
    approval_status: str | None,
    parallel_status: str,
    research_status: str,
    estimation_status: str,
) -> str:
    if approval_status != "approved":
        return "Waiting for approval"
    if research_status == "completed" and estimation_status == "completed":
        return "Both branches completed"
    if parallel_status == "running":
        return "Running in parallel"
    if "completed" in (research_status, estimation_status) and (
        "failed" in (research_status, estimation_status)
        or "retry_required" in (research_status, estimation_status)
    ):
        return "One branch completed · Awaiting retry"
    if "completed" in (research_status, estimation_status):
        return "One branch completed"
    if "retry_required" in (research_status, estimation_status):
        return "Awaiting retry"
    if parallel_status == "failed":
        return "Failed"
    return "Ready to execute"


def render_page() -> None:
    """Render the Phase 7 & 8 Research and Estimation progress and inspection page."""
    settings = get_cached_settings()
    st.caption(
        "Phase 7 & 8: run Researcher and Estimator concurrently after Checkpoint 1 approval, "
        "inspect source-attributed evidence, and review deterministic effort and pricing."
    )

    auth_actor = require_production_auth(settings, resource_label="Research & estimation workspace")
    if not is_database_configured(settings):
        st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
        st.stop()
        return

    if auth_actor:
        effective_actor: str | None = auth_actor
    elif settings.app_env == "development":
        effective_actor = st.text_input(
            "Reviewer identity (development mode)",
            value="dev-reviewer@noorisys.local",
            key="p8_dev_actor",
        ).strip()
    else:
        st.error("Authentication is required.", icon=":material/lock:")
        st.stop()
        return

    tenders = run_db_or_stop(list_tenders) or []
    if not tenders:
        st.info("No tender documents found. Upload and analyze a tender first.")
        st.stop()
        return

    tender_map = {t.id: f"{t.title} ({format_language(t.language)})" for t in tenders}
    selected_tid = st.selectbox(
        "Select tender document",
        options=[str(t.id) for t in tenders],
        format_func=lambda tid: tender_map.get(UUID(tid), tid),
        key="p8_tender_select",
    )
    if not selected_tid:
        st.stop()
        return

    tender_uuid = UUID(selected_tid)

    def _load_run_bundle(s: Session):
        run = get_latest_run_for_tender(s, tender_uuid, created_by=auth_actor)
        if run is None:
            return None
        approval = get_checkpoint_1_approval(s, run.id)
        research = load_research_result(s, run.id)
        estimate = load_estimate_result(s, run.id)
        total_cost = get_run_total_cost(s, run.id)
        duration_ms = get_parallel_branch_duration_ms(s, run.id)
        return run, approval, research, estimate, total_cost, duration_ms

    bundle = run_db_or_stop(_load_run_bundle)
    if bundle is None:
        st.info("No run recorded yet for this tender. Run Tender requirements analysis first.")
        st.stop()
        return

    run, approval, research_res, estimate_res, total_cost, agent_duration_ms = bundle
    approval_status = approval.status if approval is not None else "pending"
    r_status = run.research_status or "pending"
    e_status = run.estimation_status or "pending"
    p_status = run.parallel_execution_status or "pending"
    stage_label = _format_parallel_stage(
        approval_status=approval_status,
        parallel_status=p_status,
        research_status=r_status,
        estimation_status=e_status,
    )

    with st.container(border=True):
        st.subheader("Parallel execution status")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Run ID", str(run.id)[:8])
        c2.metric("Checkpoint 1", approval_status.capitalize())
        c3.metric("Parallel stage", stage_label)
        c4.metric("Cost consumed", f"${total_cost:.4f} / ${DEFAULT_RUN_BUDGET_USD:.2f}")

        b1, b2, b3, b4 = st.columns(4)
        b1.metric("Researcher branch", _BRANCH_LABELS.get(r_status, r_status))
        b2.metric("Estimator branch", _BRANCH_LABELS.get(e_status, e_status))
        b3.metric("Agent duration", f"{agent_duration_ms} ms")
        b4.metric("Matrix version", f"v{run.requirements_version or 1}")

    if run.research_error:
        st.error(run.research_error, title="Researcher branch error")
    if run.estimation_error:
        st.error(run.estimation_error, title="Estimator branch error")

    is_approved = approval_status == "approved" and run.status != "rejected"
    both_done = r_status == "completed" and e_status == "completed"

    if not is_approved:
        st.warning(
            "Checkpoint 1 approval is required before Researcher and Estimator can execute.",
            icon=":material/lock:",
        )
    else:
        btn_label = (
            "Re-check / sync parallel branches"
            if both_done
            else (
                "Retry incomplete branch"
                if "failed" in (r_status, e_status) or "retry_required" in (r_status, e_status)
                else "Run Researcher & Estimator in parallel"
            )
        )
        if st.button(
            btn_label,
            type="primary",
            icon=":material/play_arrow:",
            disabled=both_done,
            key=f"p8_run_btn_{run.id}",
        ):
            with st.spinner("Running Researcher and Estimator concurrently via LangGraph..."):
                try:
                    router = ProviderRouter.from_settings(settings)
                    retrieval_svc = RetrievalService(settings=settings)
                    outcome = run_phase8_parallel(
                        run_id=run.id,
                        router=router,
                        retrieval_service=retrieval_svc,
                        actor=effective_actor,
                        session_factory=session_scope,
                        settings=settings,
                    )
                    st.success(f"Parallel execution finished: {outcome.parallel_execution_status}.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Parallel execution failed: {format_ui_error(exc)}")

    if research_res is not None:
        with st.container(border=True):
            st.subheader("Researcher evidence")
            rc1, rc2, rc3, rc4 = st.columns(4)
            rc1.metric("Evidence items", len(research_res.evidence_items))
            rc2.metric("Matched documents", research_res.matched_document_count)
            rc3.metric("Missing warnings", len(research_res.missing_evidence_warnings))
            rc4.metric("Retrieval duration", f"{research_res.retrieval_duration_ms} ms")

            if research_res.missing_evidence_warnings:
                for warn in research_res.missing_evidence_warnings:
                    st.warning(
                        f"{warn.area}: {warn.reason}",
                        icon=":material/warning:",
                    )

            if research_res.evidence_items:
                ev_rows = [
                    {
                        "ID": ev.evidence_id,
                        "Source Document": ev.source_document_title,
                        "Type": ev.source_document_type,
                        "Classification": (
                            "Synthetic Reference" if ev.is_synthetic else "Production Case Study"
                        ),
                        "Language": ev.original_language.upper(),
                        "Location": ev.source_location,
                        "Section": ev.proposal_section or "General",
                        "Status": ev.verification_status,
                        "Score": ev.relevance_score,
                        "Requirements": ", ".join(ev.related_requirement_ids),
                    }
                    for ev in research_res.evidence_items
                ]
                st.dataframe(
                    pd.DataFrame(ev_rows),
                    width="stretch",
                    hide_index=True,
                )

                selected_ev_id = st.selectbox(
                    "Inspect source excerpt",
                    options=[ev.evidence_id for ev in research_res.evidence_items],
                    key=f"p8_ev_inspect_{run.id}",
                )
                chosen = next(
                    (ev for ev in research_res.evidence_items if ev.evidence_id == selected_ev_id),
                    None,
                )
                if chosen is not None:
                    st.caption(
                        f"Document ID: `{chosen.source_document_id}` · "
                        f"Chunk ID: `{chosen.source_chunk_id}` · {chosen.source_location}"
                    )
                    st.text(chosen.exact_excerpt)
                    if chosen.supporting_explanation:
                        st.info(chosen.supporting_explanation)

    if estimate_res is not None:
        with st.container(border=True):
            st.subheader("Estimator effort & deterministic pricing")
            ec1, ec2, ec3, ec4 = st.columns(4)
            ec1.metric("Estimated modules", len(estimate_res.modules))
            ec2.metric("Total hours", f"{estimate_res.total_hours:.2f} h")
            ec3.metric("Base cost", f"${estimate_res.base_cost_usd:,.2f}")
            ec4.metric(
                f"Total (+{estimate_res.contingency_pct:.0f}% contingency)",
                f"${estimate_res.total_cost_usd:,.2f}",
            )
            st.caption(
                f"Rate card v{estimate_res.rate_card_version} · "
                f"Estimation template v{estimate_res.estimation_template_version} · "
                f"Contingency: ${estimate_res.contingency_usd:,.2f}"
            )

            mod_rows = [
                {
                    "Module": m.module_name,
                    "Hours": float(m.module_hours),
                    "Subtotal (USD)": float(m.module_subtotal_usd),
                    "Requirements": ", ".join(m.related_requirement_ids),
                    "Scope": m.scope_description,
                }
                for m in estimate_res.modules
            ]
            st.dataframe(pd.DataFrame(mod_rows), width="stretch", hide_index=True)

            if estimate_res.role_summary:
                role_rows = [
                    {
                        "Role": r.role,
                        "Hours": float(r.total_hours),
                        "Hourly Rate (USD)": float(r.hourly_rate_usd),
                        "Total Cost (USD)": float(r.total_cost_usd),
                    }
                    for r in estimate_res.role_summary
                ]
                st.dataframe(pd.DataFrame(role_rows), width="stretch", hide_index=True)

            if estimate_res.assumptions:
                st.markdown("**Assumptions**")
                for assumption in estimate_res.assumptions:
                    st.text(f"• {assumption}")
            if estimate_res.risks:
                st.markdown("**Risks**")
                for risk in estimate_res.risks:
                    st.text(f"• {risk}")


render_page()
