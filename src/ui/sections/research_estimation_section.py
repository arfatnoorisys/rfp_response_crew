"""Step 3: Research and Estimation section."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from src.agents.supervisor import WorkflowSnapshot, run_phase8_parallel
from src.database.models.approval import Approval
from src.database.models.run import Run
from src.database.session import session_scope
from src.providers.router import ProviderRouter
from src.schemas.estimate import EstimateResult
from src.schemas.evidence import ResearchResult
from src.services.retrieval import RetrievalService
from src.ui.context import format_ui_error

_BRANCH_LABELS: dict[str, str] = {
    "pending": "Waiting",
    "running": "In progress",
    "completed": "Completed",
    "failed": "Failed",
    "retry_required": "Retry required",
}


def render_research_estimation_section(
    *,
    settings: Any,
    effective_actor: str,
    run: Run,
    approval: Approval | None,
    research_res: ResearchResult | None,
    estimate_res: EstimateResult | None,
    snapshot: WorkflowSnapshot,
) -> None:
    """Render Stage 3: Research and Estimation with two clear business panels."""
    st.subheader("Stage 3 of 6: Research & Estimation")
    st.caption(
        "Review past-project evidence retrieved from the Noorisys library alongside "
        "deterministic effort and pricing calculations."
    )

    approval_status = approval.status if approval is not None else "pending"
    r_status = run.research_status or "pending"
    e_status = run.estimation_status or "pending"
    is_approved = approval_status == "approved" and run.status != "rejected"
    both_done = r_status == "completed" and e_status == "completed"
    has_error = "failed" in (r_status, e_status) or "retry_required" in (r_status, e_status)

    if not is_approved:
        st.warning(
            "Requirements approval is required before research and estimation can run.",
            title="Waiting for requirements approval",
            icon=":material/lock:",
        )
    elif has_error:
        if st.button(
            "Retry incomplete stage",
            type="primary",
            icon=":material/refresh:",
            key=f"ws_p8_run_btn_{run.id}",
        ):
            with st.spinner("Retrying incomplete research or estimation branch..."):
                try:
                    router = ProviderRouter.from_settings(settings)
                    retrieval_svc = RetrievalService(settings=settings)
                    run_phase8_parallel(
                        run_id=run.id,
                        router=router,
                        retrieval_service=retrieval_svc,
                        actor=effective_actor,
                        session_factory=session_scope,
                        settings=settings,
                        run_writer_after_join=True,
                        run_compliance_after_writer=True,
                    )
                    st.success("Research and estimation completed.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Execution failed: {format_ui_error(exc)}")
    elif not both_done:
        st.info(
            "Researcher and Estimator are running automatically in parallel.",
            icon=":material/sync:",
        )

    panel_r, panel_e = st.columns(2)

    with panel_r:
        with st.container(border=True):
            st.markdown("#### :material/search: Past-Project Evidence")
            with st.grid(3, min_column_width=145):
                st.metric("Status", _BRANCH_LABELS.get(r_status, r_status), border=True)
                st.metric(
                    "Evidence items",
                    len(research_res.evidence_items) if research_res else 0,
                    border=True,
                )
                st.metric(
                    "Source documents",
                    research_res.matched_document_count if research_res else 0,
                    border=True,
                )

            if run.research_error:
                st.error(run.research_error, title="Research error")

            if research_res is None:
                if r_status == "pending":
                    st.info("Evidence retrieval has not run yet.")
                elif r_status != "failed":
                    st.info("No evidence items recorded for this run.")
            else:
                synthetic_count = sum(1 for ev in research_res.evidence_items if ev.is_synthetic)
                if synthetic_count:
                    st.warning(
                        f"{synthetic_count} evidence item(s) come from Synthetic Test Documents "
                        "and must not be presented as real Noorisys client experience.",
                        icon=":material/science:",
                    )

                for warn in research_res.missing_evidence_warnings:
                    st.warning(f"**{warn.area}:** {warn.reason}", icon=":material/warning:")

                if research_res.evidence_items:
                    ev_rows = [
                        {
                            "ID": ev.evidence_id,
                            "Source Document": ev.source_document_title,
                            "Source Type": (
                                "Synthetic Test Data" if ev.is_synthetic else "Verified Case Study"
                            ),
                            "Location": ev.source_location,
                            "Linked Requirements": ", ".join(ev.related_requirement_ids) or "—",
                        }
                        for ev in research_res.evidence_items
                    ]
                    st.dataframe(
                        pd.DataFrame(ev_rows),
                        width="stretch",
                        hide_index=True,
                        alt="Retrieved past-project evidence",
                    )

                    selected_ev_id = st.selectbox(
                        "Inspect supporting excerpt",
                        options=[ev.evidence_id for ev in research_res.evidence_items],
                        format_func=lambda eid: next(
                            (
                                f"{ev.evidence_id} · {ev.source_document_title}"
                                for ev in research_res.evidence_items
                                if ev.evidence_id == eid
                            ),
                            eid,
                        ),
                        key=f"ws_ev_inspect_{run.id}",
                    )
                    chosen = next(
                        (
                            ev
                            for ev in research_res.evidence_items
                            if ev.evidence_id == selected_ev_id
                        ),
                        None,
                    )
                    if chosen is not None:
                        with st.container(border=True):
                            if chosen.is_synthetic:
                                st.badge("Synthetic Test Document", color="orange")
                            else:
                                st.badge("Verified Case Study", color="green")
                            st.caption(f"{chosen.source_document_title} · {chosen.source_location}")
                            st.markdown(f"> {chosen.exact_excerpt}")
                            if chosen.supporting_explanation:
                                st.info(chosen.supporting_explanation)
                else:
                    st.info("No matching past-project evidence was found in the library.")

    with panel_e:
        with st.container(border=True):
            st.markdown("#### :material/calculate: Effort & Commercial Estimate")
            with st.grid(3, min_column_width=145):
                st.metric("Status", _BRANCH_LABELS.get(e_status, e_status), border=True)
                st.metric(
                    "Total effort",
                    f"{estimate_res.total_hours:,.1f} hrs" if estimate_res is not None else "—",
                    border=True,
                )
                st.metric(
                    "Total estimate (USD)",
                    f"${estimate_res.total_cost_usd:,.2f}" if estimate_res is not None else "—",
                    border=True,
                )

            if run.estimation_error:
                st.error(run.estimation_error, title="Estimation error")

            if estimate_res is None:
                if e_status == "pending":
                    st.info("Effort estimation has not run yet.")
                elif e_status != "failed":
                    st.info("Estimate data is unavailable for this run.")
            else:
                st.caption(
                    "Calculated deterministically from approved rate cards and estimation "
                    "templates. These figures are authoritative and cannot be altered by the "
                    "proposal writer. Estimates require commercial sign-off before client issue."
                )
                with st.grid(3, min_column_width=145):
                    st.metric("Base cost (USD)", f"${estimate_res.base_cost_usd:,.2f}", border=True)
                    st.metric(
                        f"Contingency ({estimate_res.contingency_pct:.0f}%)",
                        f"${estimate_res.contingency_usd:,.2f}",
                        border=True,
                    )
                    st.metric("Modules", len(estimate_res.modules), border=True)

                mod_rows = [
                    {
                        "Module": m.module_name,
                        "Hours": f"{float(m.module_hours):,.1f}",
                        "Subtotal (USD)": f"${float(m.module_subtotal_usd):,.2f}",
                        "Requirements": ", ".join(m.related_requirement_ids) or "—",
                    }
                    for m in estimate_res.modules
                ]
                st.dataframe(
                    pd.DataFrame(mod_rows),
                    width="stretch",
                    hide_index=True,
                    alt="Estimated modules breakdown",
                )

                if estimate_res.role_summary:
                    role_rows = [
                        {
                            "Role": r.role,
                            "Hours": f"{float(r.total_hours):,.1f}",
                            "Rate (USD/hr)": f"${float(r.hourly_rate_usd):,.2f}",
                            "Total (USD)": f"${float(r.total_cost_usd):,.2f}",
                        }
                        for r in estimate_res.role_summary
                    ]
                    st.dataframe(
                        pd.DataFrame(role_rows),
                        width="stretch",
                        hide_index=True,
                        alt="Role hours and pricing summary",
                    )

                if estimate_res.assumptions:
                    with st.expander(
                        f"Assumptions ({len(estimate_res.assumptions)})", expanded=False
                    ):
                        for item in estimate_res.assumptions:
                            st.markdown(f"- {item}")

                if estimate_res.risks:
                    with st.expander(
                        f"Risks & exclusions ({len(estimate_res.risks)})", expanded=False
                    ):
                        for item in estimate_res.risks:
                            st.markdown(f"- {item}")
