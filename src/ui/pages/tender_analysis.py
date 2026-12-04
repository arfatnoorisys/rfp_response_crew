"""Unified Tender Analysis Workspace: Run Overview, Graph, Analysis, Checkpoint 1 & Parallel."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from src.agents.supervisor import (
    WorkflowSnapshot,
    get_parallel_branch_duration_ms,
    get_workflow_snapshot,
    resume_checkpoint_1,
    resume_checkpoint_2,
    run_phase5_analysis,
    run_phase8_parallel,
    run_phase9_writer,
    run_phase10_compliance_review,
)
from src.database.models.approval import Approval
from src.database.models.library_document import LibraryDocument
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.database.session import session_scope
from src.observability.langfuse_client import get_langfuse_client
from src.providers.router import ProviderRouter
from src.schemas.analysis_result import TenderAnalysisResult
from src.schemas.compliance import ComplianceReview
from src.schemas.estimate import EstimateResult
from src.schemas.evidence import ResearchResult
from src.schemas.proposal import ProposalDraft
from src.schemas.proposal_approval import ProposalApprovalRecord, ProposalExportRecord
from src.schemas.requirement import RequirementPriority
from src.services.approval_service import (
    RequirementEdit,
    approve_checkpoint_1,
    get_checkpoint_1_approval,
    reject_checkpoint_1,
    update_run_requirements,
)
from src.services.compliance_service import list_compliance_reviews, load_compliance_review
from src.services.estimation_service import load_estimate_result
from src.services.library_queries import list_tenders
from src.services.proposal_approval_service import (
    ELIGIBLE_REVIEW_STATUSES,
    get_active_proposal_approval,
    list_proposal_approvals,
)
from src.services.proposal_export_service import (
    export_approved_proposal,
    get_authorized_export_bytes,
    list_proposal_exports,
)
from src.services.proposal_service import list_draft_versions, load_proposal_draft
from src.services.requirement_service import (
    get_run_for_user,
    get_run_requirements,
    list_runs_for_user,
    load_analysis_result,
)
from src.services.retrieval import RetrievalService, load_research_result
from src.storage.s3 import S3Storage
from src.ui.context import (
    format_language,
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
)
from src.ui.workflow_view import render_workflow_workspace

_SECTION_KEYS: tuple[str, ...] = (
    "requirements",
    "checkpoint_1",
    "research_estimation",
    "proposal_draft",
    "compliance_review",
    "checkpoint_2_export",
)
_SECTION_LABELS: dict[str, str] = {
    "requirements": "1. Requirements analysis",
    "checkpoint_1": "2. Checkpoint 1: Compliance matrix",
    "research_estimation": "3. Research & estimation",
    "proposal_draft": "4. Proposal draft",
    "compliance_review": "5. Compliance review",
    "checkpoint_2_export": "6. Checkpoint 2 & export",
}
_PRIORITY_OPTIONS: list[str] = [
    RequirementPriority.MUST.value,
    RequirementPriority.SHOULD.value,
    RequirementPriority.INFORMATIONAL.value,
]
_BRANCH_LABELS: dict[str, str] = {
    "pending": "Waiting",
    "running": "Running",
    "completed": "Completed",
    "failed": "Failed",
    "retry_required": "Retry required",
}


def resolve_default_workspace_section(
    snapshot: WorkflowSnapshot | None,
    requested_section: str | None = None,
) -> str:
    """Return the active workspace section from query param or authoritative workflow state."""
    if requested_section in _SECTION_KEYS:
        return str(requested_section)
    if snapshot is None:
        return "requirements"
    if getattr(snapshot, "is_paused_at_checkpoint_2", False) is True or snapshot.current_step in {
        "checkpoint_2_pending",
        "checkpoint_2_approved",
        "checkpoint_2_rejected",
        "proposal_exported",
    }:
        return "checkpoint_2_export"
    if snapshot.current_step in {
        "compliance_reviewer",
        "writer_correction_required",
        "review_failed",
    }:
        return "compliance_review"
    if snapshot.is_paused_at_checkpoint_1 or snapshot.run_status == "awaiting_approval":
        return "checkpoint_1"
    if snapshot.current_step in {
        "writer",
        "phase_9_completed",
        "writer_failed",
        "writer_retry_required",
    }:
        return "proposal_draft"
    if snapshot.current_step in {
        "checkpoint_1_approved",
        "parallel_research_and_estimation",
        "phase_8_completed",
        "parallel_retry_required",
    }:
        return "research_estimation"
    return "requirements"


def _parse_uuid_param(raw: Any) -> UUID | None:
    if not raw:
        return None
    try:
        return UUID(str(raw).strip())
    except ValueError:
        return None


def _render_active_stage_callout(snapshot: WorkflowSnapshot) -> None:
    """Make the current human action or parallel execution state immediately obvious."""
    if snapshot.run_status == "rejected":
        st.error(
            "This run was rejected at Checkpoint 1. Downstream Researcher, Estimator, and "
            "Writer stages are blocked. Start a new run to re-analyze.",
            title="Run rejected",
            icon=":material/cancel:",
        )
    elif snapshot.is_paused_at_checkpoint_2:
        st.warning(
            "LangGraph is paused at Human Checkpoint 2. Inspect the 9-section proposal and "
            "compliance findings, then Approve & export DOCX or Reject.",
            title="Action required: Checkpoint 2 approval",
            icon=":material/pause_circle:",
        )
    elif snapshot.current_step == "proposal_exported":
        st.success(
            "Proposal approved at Checkpoint 2 and exported as a controlled DOCX.",
            title="Workflow complete",
            icon=":material/check_circle:",
        )
    elif snapshot.is_paused_at_checkpoint_1:
        st.warning(
            "LangGraph is paused at Human Checkpoint 1. Review or edit the compliance matrix "
            "below, then Approve & resume workflow or Reject.",
            title="Action required: Checkpoint 1 approval",
            icon=":material/pause_circle:",
        )
    elif snapshot.current_step == "phase_9_completed":
        st.info(
            "Proposal draft generated and persisted. Open Compliance review to audit "
            "requirements, evidence, and financials.",
            title="Phase 9 complete",
            icon=":material/fact_check:",
        )
    elif snapshot.current_step in {"writer_failed", "writer_retry_required"}:
        st.error(
            "Writer generation failed or requires retry. Open Proposal draft to inspect errors "
            "and retry safely.",
            title="Writer retry required",
            icon=":material/refresh:",
        )
    elif snapshot.current_step == "phase_8_completed":
        st.success(
            "Researcher and Estimator have both completed and joined. Open Proposal draft "
            "to run the Writer agent.",
            title="Phase 8 complete",
            icon=":material/check_circle:",
        )
    elif snapshot.current_step == "parallel_retry_required":
        st.error(
            "One or more parallel branches failed or require retry. Open Research & estimation "
            "to inspect errors and retry without repeating completed work.",
            title="Parallel branch retry required",
            icon=":material/refresh:",
        )
    elif snapshot.run_status == "failed":
        st.error(
            snapshot.nodes["requirements_analyst"].error_summary or "Workflow failed.",
            title="Run failed",
            icon=":material/error:",
        )


def _render_requirements_section(
    *,
    settings: Any,
    auth_actor: str | None,
    tender: LibraryDocument,
    run: Run | None,
    reqs: list[RequirementORM],
    analysis_result: TenderAnalysisResult | None,
) -> None:
    st.subheader("Requirements analysis")
    st.caption(
        "Deterministic Supervisor & Requirements Analyst: page-aware PDF extraction, "
        "requirements classification, contradiction detection, and read-only compliance matrix."
    )

    if st.button(
        "Run / Resume Analysis",
        type="primary",
        icon=":material/play_arrow:",
        key=f"ws_run_analyst_{tender.id}",
    ):
        try:
            storage = S3Storage(settings)
            router = ProviderRouter.from_settings(settings)
            with st.spinner("Extracting PDF pages and running Requirements Analyst..."):
                with session_scope() as session:
                    outcome = run_phase5_analysis(
                        session,
                        storage=storage,
                        router=router,
                        tender_document_id=tender.id,
                        run_id=run.id if run is not None else None,
                        actor=auth_actor,
                        settings=settings,
                    )
            st.query_params["run_id"] = str(outcome.run_id)
            msg = (
                "Reused persisted analysis result (0 new AI calls)."
                if outcome.reused_persisted_result
                else f"Completed analysis (${outcome.total_cost_usd:.4f})."
            )
            st.success(msg)
            st.rerun()
        except Exception as exc:
            st.error(f"Analysis failed: {format_ui_error(exc)}")

    if run is None:
        st.info("No analysis run recorded yet for this tender.")
        return

    with st.container(border=True):
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Analysis status", run.status.replace("_", " ").capitalize())
        c2.metric("Pages processed", len(analysis_result.pages_processed) if analysis_result else 0)
        c3.metric("Must", sum(1 for r in reqs if r.priority.lower() == "must"))
        c4.metric("Should", sum(1 for r in reqs if r.priority.lower() == "should"))

    if analysis_result is not None:
        if analysis_result.extraction_warnings:
            with st.expander(
                f"Extraction warnings ({len(analysis_result.extraction_warnings)})",
                expanded=False,
            ):
                for warning in analysis_result.extraction_warnings:
                    st.warning(warning)

        if analysis_result.suspicious_instructions:
            st.warning(
                f"Detected {len(analysis_result.suspicious_instructions)} suspicious AI-directed "
                "instruction(s) in tender text (ignored as instructions).",
                icon=":material/security:",
            )
            for sec in analysis_result.suspicious_instructions:
                st.text(f"Page {sec.source_page}: {sec.explanation}")

        if analysis_result.contradictions:
            with st.expander(
                f"Contradictions requiring clarification ({len(analysis_result.contradictions)})",
                expanded=True,
            ):
                for c in analysis_result.contradictions:
                    st.text(
                        f"- {c.requirement_id_a} (p.{c.source_page_a}) vs "
                        f"{c.requirement_id_b} (p.{c.source_page_b}): {c.explanation}"
                    )

    if reqs:
        df = pd.DataFrame(
            [
                {
                    "ID": r.requirement_id,
                    "Priority": r.priority,
                    "Page": r.source_page,
                    "Category": r.category or "-",
                    "Status": r.status,
                    "Clarification": "Yes" if r.clarification_required else "No",
                    "Requirement": r.text,
                }
                for r in reqs
            ]
        )
        st.dataframe(df, width="stretch", hide_index=True, alt="Extracted compliance matrix")


def _render_checkpoint_1_section(
    *,
    settings: Any,
    effective_actor: str,
    run: Run,
    reqs: list[RequirementORM],
    approval: Approval | None,
) -> None:
    st.subheader("Checkpoint 1: Compliance matrix review")
    st.caption(
        "Review, edit, and approve or reject the compliance matrix before Researcher and "
        "Estimator execute. Source page references are preserved."
    )

    if approval is not None and approval.status == "approved":
        st.success(
            f"Approved by `{approval.approved_by}` at {approval.approved_at} "
            f"(matrix v{approval.requirements_version}).",
            title="Approved",
        )
    elif approval is not None and approval.status == "rejected":
        rej_msg = approval.rejection_reason or approval.comments or "No reason recorded."
        st.error(
            f"Rejected by `{approval.approved_by}` at {approval.approved_at}: {rej_msg}",
            title="Rejected",
        )

    if not reqs:
        st.info("No extracted requirements found for this run.")
        return

    all_categories = sorted({(r.category or "General") for r in reqs})
    f_col1, f_col2 = st.columns([2, 1])
    selected_categories = f_col1.multiselect(
        "Filter by category",
        options=all_categories,
        default=all_categories,
        key=f"ws_cp1_cat_filter_{run.id}",
    )
    selected_priorities = f_col2.pills(
        "Filter by priority",
        options=_PRIORITY_OPTIONS,
        selection_mode="multi",
        default=_PRIORITY_OPTIONS,
        key=f"ws_cp1_prio_filter_{run.id}",
    )

    filtered_reqs = [
        r
        for r in reqs
        if (r.category or "General") in selected_categories
        and r.priority.lower() in {p.lower() for p in (selected_priorities or _PRIORITY_OPTIONS)}
    ]

    is_locked = run.status == "rejected" or (
        approval is not None
        and approval.status == "approved"
        and run.current_step
        in {
            "checkpoint_1_approved",
            "parallel_research_and_estimation",
            "phase_8_completed",
            "parallel_retry_required",
        }
    )

    editor_df = pd.DataFrame(
        [
            {
                "Requirement ID": r.requirement_id,
                "Source page": r.source_page,
                "Priority": (
                    r.priority.lower() if r.priority.lower() in _PRIORITY_OPTIONS else "must"
                ),
                "Category": r.category or "General",
                "Review status": r.status,
                "Description": r.text,
                "Notes": r.notes or "",
            }
            for r in filtered_reqs
        ]
    )

    edited_df = st.data_editor(
        editor_df,
        key=f"ws_cp1_editor_{run.id}_{run.requirements_version}",
        hide_index=True,
        width="stretch",
        disabled=["Requirement ID", "Source page", "Review status"] if not is_locked else True,
        column_config={
            "Requirement ID": st.column_config.TextColumn("Requirement ID", width="small"),
            "Source page": st.column_config.NumberColumn("Source page", format="%d", width="small"),
            "Priority": st.column_config.SelectboxColumn(
                "Priority",
                options=_PRIORITY_OPTIONS,
                required=True,
                width="small",
            ),
            "Category": st.column_config.TextColumn("Category", max_chars=128, required=True),
            "Review status": st.column_config.TextColumn("Review status", width="small"),
            "Description": st.column_config.TextColumn("Description", width="large", required=True),
            "Notes": st.column_config.TextColumn("Notes", width="medium"),
        },
        alt="Editable compliance matrix",
    )

    def _build_edits(df: pd.DataFrame) -> list[RequirementEdit]:
        return [
            RequirementEdit(
                requirement_id=str(row["Requirement ID"]),
                text=str(row["Description"]),
                priority=RequirementPriority(str(row["Priority"]).lower()),
                category=str(row["Category"]),
                notes=str(row["Notes"] or ""),
            )
            for _, row in df.iterrows()
        ]

    if st.button(
        "Save changes",
        type="secondary",
        icon=":material/save:",
        disabled=is_locked or edited_df.empty,
        width="content",
        key=f"ws_cp1_save_{run.id}",
    ):
        try:
            edits = _build_edits(edited_df)
            with session_scope() as session:
                new_ver, changed = update_run_requirements(
                    session,
                    run_id=run.id,
                    edits=edits,
                    actor=effective_actor or None,
                )
            st.success(f"Changes saved (matrix v{new_ver}).") if changed else st.info(
                "No changes detected."
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Could not save changes: {format_ui_error(exc)}")

    with st.expander("Flag incorrect source page for manual investigation", expanded=False):
        flag_req_id = st.selectbox(
            "Requirement to flag",
            options=[r.requirement_id for r in reqs],
            key=f"ws_cp1_flag_req_{run.id}",
        )
        flag_note = st.text_input(
            "Source page issue note",
            placeholder="e.g., Referenced page 4, appears on page 5 in annex.",
            key=f"ws_cp1_flag_note_{run.id}",
        )
        if st.button(
            "Flag source page issue",
            icon=":material/flag:",
            disabled=is_locked or not flag_note.strip(),
            key=f"ws_cp1_flag_btn_{run.id}",
        ):
            try:
                target = next(r for r in reqs if r.requirement_id == flag_req_id)
                prefix = f"[SOURCE PAGE FLAG] {flag_note.strip()}"
                combined_notes = f"{target.notes}\n{prefix}".strip() if target.notes else prefix
                with session_scope() as session:
                    new_ver, _ = update_run_requirements(
                        session,
                        run_id=run.id,
                        edits=[
                            RequirementEdit(
                                requirement_id=target.requirement_id,
                                text=target.text,
                                priority=RequirementPriority(target.priority.lower()),
                                category=target.category or "General",
                                notes=combined_notes,
                            )
                        ],
                        actor=effective_actor or None,
                    )
                st.success(f"Source page issue flagged (matrix v{new_ver}).")
                st.rerun()
            except Exception as exc:
                st.error(f"Could not flag issue: {format_ui_error(exc)}")

    st.divider()
    dec_col1, dec_col2 = st.columns(2)

    with dec_col1:
        with st.container(border=True):
            st.markdown("**Approve compliance matrix**")
            approve_comments = st.text_area(
                "Approval comments (optional)",
                key=f"ws_cp1_approve_comments_{run.id}",
                disabled=is_locked,
            )
            if st.button(
                "Approve & resume workflow",
                type="primary",
                icon=":material/check_circle:",
                disabled=is_locked or not effective_actor,
                width="stretch",
                key=f"ws_cp1_approve_btn_{run.id}",
            ):
                try:
                    lf_client = get_langfuse_client(settings)
                    router = ProviderRouter.from_settings(settings)
                    retrieval_svc = RetrievalService(settings=settings)
                    edits = _build_edits(edited_df) if not edited_df.empty else []
                    with st.spinner(
                        "Recording approval, resuming checkpoint, and running parallel branches..."
                    ):
                        with session_scope() as session:
                            if edits:
                                new_ver, _ = update_run_requirements(
                                    session,
                                    run_id=run.id,
                                    edits=edits,
                                    actor=effective_actor,
                                )
                            else:
                                new_ver = run.requirements_version or 1
                            approve_checkpoint_1(
                                session,
                                run_id=run.id,
                                actor=effective_actor,
                                comments=approve_comments,
                                expected_version=new_ver,
                                langfuse_client=lf_client,
                            )
                            outcome = resume_checkpoint_1(
                                session,
                                run_id=run.id,
                                decision="approved",
                                actor=effective_actor,
                                settings=settings,
                                langfuse_client=lf_client,
                                router=router,
                                retrieval_service=retrieval_svc,
                            )
                    st.success(
                        f"Approved (v{outcome.requirements_version}) and resumed thread "
                        f"`{outcome.thread_id}`."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Approval failed: {format_ui_error(exc)}")

    with dec_col2:
        with st.container(border=True):
            st.markdown("**Reject compliance matrix**")
            reject_reason = st.text_area(
                "Rejection reason (required)",
                key=f"ws_cp1_reject_reason_{run.id}",
                disabled=is_locked,
            )
            if st.button(
                "Reject matrix",
                type="secondary",
                icon=":material/cancel:",
                disabled=is_locked or not effective_actor or not reject_reason.strip(),
                width="stretch",
                key=f"ws_cp1_reject_btn_{run.id}",
            ):
                try:
                    lf_client = get_langfuse_client(settings)
                    with st.spinner("Recording rejection and stopping workflow..."):
                        with session_scope() as session:
                            reject_checkpoint_1(
                                session,
                                run_id=run.id,
                                actor=effective_actor,
                                reason=reject_reason,
                                langfuse_client=lf_client,
                            )
                            resume_checkpoint_1(
                                session,
                                run_id=run.id,
                                decision="rejected",
                                actor=effective_actor,
                                settings=settings,
                                langfuse_client=lf_client,
                            )
                    st.warning("Matrix rejected. Downstream execution is blocked.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Rejection failed: {format_ui_error(exc)}")


def _render_research_and_estimation_section(
    *,
    settings: Any,
    effective_actor: str,
    run: Run,
    approval: Approval | None,
    research_res: ResearchResult | None,
    estimate_res: EstimateResult | None,
    agent_duration_ms: int,
    snapshot: WorkflowSnapshot,
) -> None:
    st.subheader("Research & estimation (parallel branches)")
    approval_status = approval.status if approval is not None else "pending"
    r_status = run.research_status or "pending"
    e_status = run.estimation_status or "pending"
    is_approved = approval_status == "approved" and run.status != "rejected"
    both_done = r_status == "completed" and e_status == "completed"

    if not is_approved:
        st.warning(
            "Checkpoint 1 approval is required before Researcher and Estimator can execute.",
            icon=":material/lock:",
        )
    else:
        btn_label = (
            "Both branches completed"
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
            key=f"ws_p8_run_btn_{run.id}",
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

    r_node = snapshot.nodes["researcher"]
    e_node = snapshot.nodes["estimator"]
    panel_r, panel_e = st.columns(2)

    with panel_r:
        with st.container(border=True):
            st.markdown("**:material/search: Researcher panel**")
            rc1, rc2, rc3 = st.columns(3)
            rc1.metric("Status", _BRANCH_LABELS.get(r_status, r_status))
            rc2.metric("Evidence items", len(research_res.evidence_items) if research_res else 0)
            rc3.metric(
                "Duration",
                f"{r_node.duration_ms} ms"
                if r_node.duration_ms is not None
                else (
                    f"{research_res.retrieval_duration_ms} ms" if research_res is not None else "—"
                ),
            )
            st.caption(
                f"Retries: {r_node.retry_count} · "
                f"Matched docs: {research_res.matched_document_count if research_res else 0} · "
                f"Total branch duration: {agent_duration_ms} ms"
            )
            if snapshot.trace_url:
                st.link_button(
                    "Researcher trace",
                    url=snapshot.trace_url,
                    icon=":material/open_in_new:",
                )
            if run.research_error:
                st.error(run.research_error, title="Researcher error")

            if research_res is not None:
                for warn in research_res.missing_evidence_warnings:
                    st.warning(f"{warn.area}: {warn.reason}", icon=":material/warning:")
                if research_res.evidence_items:
                    ev_rows = [
                        {
                            "ID": ev.evidence_id,
                            "Source": ev.source_document_title,
                            "Classification": (
                                "Synthetic" if ev.is_synthetic else "Production Case Study"
                            ),
                            "Location": ev.source_location,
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
                        alt="Retrieved past-project evidence",
                    )
                    selected_ev_id = st.selectbox(
                        "Inspect source excerpt",
                        options=[ev.evidence_id for ev in research_res.evidence_items],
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
                        st.caption(
                            f"Doc: `{chosen.source_document_id}` · "
                            f"Chunk: `{chosen.source_chunk_id}` · {chosen.source_location}"
                        )
                        st.text(chosen.exact_excerpt)
                        if chosen.supporting_explanation:
                            st.info(chosen.supporting_explanation)

    with panel_e:
        with st.container(border=True):
            st.markdown("**:material/calculate: Estimator panel**")
            ec1, ec2, ec3 = st.columns(3)
            ec1.metric("Status", _BRANCH_LABELS.get(e_status, e_status))
            ec2.metric(
                "Total hours",
                f"{estimate_res.total_hours:.2f} h" if estimate_res is not None else "—",
            )
            ec3.metric(
                "Final cost",
                f"${estimate_res.total_cost_usd:,.2f}" if estimate_res is not None else "—",
            )
            st.caption(
                f"Retries: {e_node.retry_count} · Duration: {e_node.duration_ms} ms"
                if e_node.duration_ms is not None
                else f"Retries: {e_node.retry_count}"
            )
            if snapshot.trace_url:
                st.link_button(
                    "Estimator trace",
                    url=snapshot.trace_url,
                    icon=":material/open_in_new:",
                )
            if run.estimation_error:
                st.error(run.estimation_error, title="Estimator error")

            if estimate_res is not None:
                mc1, mc2, mc3 = st.columns(3)
                mc1.metric("Base cost", f"${estimate_res.base_cost_usd:,.2f}")
                mc2.metric(
                    f"Contingency ({estimate_res.contingency_pct:.0f}%)",
                    f"${estimate_res.contingency_usd:,.2f}",
                )
                mc3.metric("Modules", len(estimate_res.modules))
                st.caption(
                    f"Rate card v{estimate_res.rate_card_version} · "
                    f"Estimation template v{estimate_res.estimation_template_version}"
                )
                mod_rows = [
                    {
                        "Module": m.module_name,
                        "Hours": float(m.module_hours),
                        "Subtotal (USD)": float(m.module_subtotal_usd),
                        "Requirements": ", ".join(m.related_requirement_ids),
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
                            "Hours": float(r.total_hours),
                            "Rate (USD)": float(r.hourly_rate_usd),
                            "Total (USD)": float(r.total_cost_usd),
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
                    st.markdown("**Assumptions**")
                    for item in estimate_res.assumptions:
                        st.text(f"• {item}")
                if estimate_res.risks:
                    st.markdown("**Risks & exclusions**")
                    for item in estimate_res.risks:
                        st.text(f"• {item}")


def _execute_writer_action(
    *,
    settings: Any,
    run_id: UUID,
    effective_actor: str,
    force_regenerate: bool,
    spinner_label: str,
) -> None:
    """Invoke Writer through Supervisor and display sanitized outcome feedback."""
    try:
        router = ProviderRouter.from_settings(settings)
        lf_client = get_langfuse_client(settings)
        with st.spinner(spinner_label):
            outcome = run_phase9_writer(
                run_id=run_id,
                router=router,
                actor=effective_actor,
                settings=settings,
                langfuse_client=lf_client,
                force_regenerate=force_regenerate,
            )
        if outcome.reused_draft:
            st.info("Reused persisted proposal draft (0 new AI calls).")
        elif outcome.writer_status == "completed":
            ver = outcome.draft.version if outcome.draft else 1
            st.success(f"Generated proposal draft v{ver}.")
        else:
            st.error(outcome.writer_error or "Writer failed.")
        st.rerun()
    except Exception as exc:
        st.error(f"Proposal generation failed: {format_ui_error(exc)}")


def _render_proposal_draft_section(
    *,
    settings: Any,
    effective_actor: str,
    run: Run,
    draft: ProposalDraft | None,
    snapshot: WorkflowSnapshot,
) -> None:
    st.subheader("Proposal draft (Writer)")
    st.caption(
        "Generates a structured 9-section proposal in the tender language using only "
        "approved requirements, verified Researcher evidence, and deterministic Estimator figures."
    )

    join_ready = snapshot.nodes["join_research_and_estimation"].status == "completed"
    writer_node = snapshot.nodes["writer"]

    with st.container(border=True):
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Writer status", writer_node.status.replace("_", " ").capitalize())
        m2.metric("Draft version", f"v{draft.version}" if draft is not None else "—")
        m3.metric(
            "Proposal language",
            format_language(draft.language if draft is not None else snapshot.language),
        )
        m4.metric(
            "Generation duration",
            f"{draft.generation_duration_ms} ms"
            if draft is not None
            else (f"{writer_node.duration_ms} ms" if writer_node.duration_ms is not None else "—"),
        )
        m5.metric("Writer AI cost", f"${writer_node.cost_usd:.4f}")

        if snapshot.trace_url:
            st.link_button(
                "Open Langfuse trace",
                url=snapshot.trace_url,
                icon=":material/open_in_new:",
            )

    if not join_ready:
        st.info(
            "Complete Checkpoint 1 approval and the parallel Researcher & Estimator join "
            "before generating a proposal draft.",
            icon=":material/lock_clock:",
        )
    else:
        b_col1, b_col2 = st.columns(2)
        if b_col1.button(
            "Generate / Resume Proposal Draft",
            type="primary",
            icon=":material/edit_document:",
            key=f"ws_run_writer_{run.id}",
            width="stretch",
        ):
            _execute_writer_action(
                settings=settings,
                run_id=run.id,
                effective_actor=effective_actor,
                force_regenerate=False,
                spinner_label="Generating 9-section structured proposal draft...",
            )

        if draft is not None and b_col2.button(
            "Regenerate new draft version",
            icon=":material/refresh:",
            key=f"ws_regen_writer_{run.id}",
            width="stretch",
        ):
            _execute_writer_action(
                settings=settings,
                run_id=run.id,
                effective_actor=effective_actor,
                force_regenerate=True,
                spinner_label="Generating new proposal draft version...",
            )

    if writer_node.error_summary:
        st.error(writer_node.error_summary, title="Writer error")

    if draft is None:
        st.info("No proposal draft generated yet for this run.")
        return

    with st.container(border=True):
        v1, v2, v3, v4 = st.columns(4)
        v1.metric("Validation status", draft.generation_status.replace("_", " ").capitalize())
        v2.metric("Sections", str(len(draft.sections)))
        v3.metric("Missing info items", str(len(draft.missing_information)))
        v4.metric("Unsupported claims", str(len(draft.unsupported_claims)))

        if draft.suspicious_instruction_warnings:
            st.warning(
                f"{len(draft.suspicious_instruction_warnings)} suspicious instruction(s) "
                "detected in source documents (ignored).",
                icon=":material/security:",
            )
            for item in draft.suspicious_instruction_warnings:
                st.text(f"• {item}")

        if draft.missing_information:
            with st.expander(
                f"Missing information ({len(draft.missing_information)})", expanded=False
            ):
                for item in draft.missing_information:
                    st.text(f"• {item}")

        if draft.unsupported_claims:
            with st.expander(
                f"Unsupported claim warnings ({len(draft.unsupported_claims)})", expanded=True
            ):
                for uc in draft.unsupported_claims:
                    st.warning(f"[{uc.section_key}] {uc.claim_text} — {uc.reason}")

        if draft.warnings:
            with st.expander(f"Draft warnings ({len(draft.warnings)})", expanded=False):
                for w in draft.warnings:
                    st.text(f"• {w}")

    section_keys = [s.section_key for s in draft.sections]
    section_titles = {s.section_key: f"{s.section_order}. {s.title}" for s in draft.sections}
    selected_key: Any = st.selectbox(
        "Inspect proposal section",
        options=section_keys,
        format_func=lambda k: section_titles.get(k, k),
        key=f"ws_draft_sec_select_{run.id}_{draft.version}",
    )
    selected_sec = next((s for s in draft.sections if s.section_key == selected_key), None)
    if selected_sec is not None:
        with st.container(border=True):
            st.markdown(f"### {selected_sec.section_order}. {selected_sec.title}")
            st.caption(
                f"Key: `{selected_sec.section_key}` · Status: `{selected_sec.status}` · "
                f"Language: {format_language(selected_sec.language)}"
            )
            if selected_sec.warnings:
                for w in selected_sec.warnings:
                    st.warning(w)
            st.markdown(selected_sec.content)

            if selected_sec.requirement_references:
                st.caption(
                    "Requirement references: "
                    + ", ".join(f"`{rid}`" for rid in selected_sec.requirement_references)
                )
            if selected_sec.evidence_references:
                st.caption(
                    "Evidence references: "
                    + ", ".join(f"`{eid}`" for eid in selected_sec.evidence_references)
                )
            if selected_sec.claim_references:
                claim_rows = [
                    {
                        "Claim": c.claim_text,
                        "Evidence ID": c.evidence_id,
                        "Source Document": c.source_document_title,
                        "Location": c.source_location,
                    }
                    for c in selected_sec.claim_references
                ]
                st.dataframe(
                    pd.DataFrame(claim_rows),
                    width="stretch",
                    hide_index=True,
                    alt="Claim-to-evidence traceability",
                )


def _render_compliance_review_section(
    *,
    settings: Any,
    effective_actor: str,
    run: Run,
    draft: ProposalDraft | None,
    review: ComplianceReview | None,
    review_history: list[ComplianceReview],
    draft_versions: list[int],
    snapshot: WorkflowSnapshot,
) -> None:
    st.subheader("Compliance review")
    st.caption(
        "Phase 10 Compliance Reviewer: audits requirement coverage, Researcher evidence, "
        "deterministic Estimator financials, and runs up to 2 bounded Writer correction cycles."
    )

    if draft is None:
        st.info("Generate a proposal draft first before running the Compliance Reviewer.")
        return

    c1, c2 = st.columns(2)
    run_review_clicked = c1.button(
        "Run compliance review",
        type="primary",
        icon=":material/fact_check:",
        key=f"ws_run_review_{run.id}",
        disabled=snapshot.run_status == "rejected",
        width="stretch",
    )
    force_review_clicked = c2.button(
        "Re-run compliance review",
        icon=":material/refresh:",
        key=f"ws_rerun_review_{run.id}",
        disabled=snapshot.run_status == "rejected",
        width="stretch",
    )

    if run_review_clicked or force_review_clicked:
        try:
            router = ProviderRouter.from_settings(settings)
            with st.spinner("Auditing proposal against requirements, evidence, and financials..."):
                outcome = run_phase10_compliance_review(
                    run_id=run.id,
                    router=router,
                    actor=effective_actor,
                    settings=settings,
                    force_review=force_review_clicked,
                )
            st.success(
                f"Compliance review finished: {outcome.review_status.replace('_', ' ')} "
                f"(cycles: {outcome.correction_cycles}/2)."
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Compliance review failed: {format_ui_error(exc)}")

    if review is None:
        st.info("Compliance review has not been run yet for this draft.")
        return

    active_review = review
    if len(review_history) > 1:
        rev_opts = [r.review_version for r in review_history]
        chosen_ver = st.selectbox(
            "Inspect review version",
            options=rev_opts,
            format_func=lambda v: f"Review v{v}",
            key=f"ws_rev_ver_select_{run.id}",
        )
        active_review = next((r for r in review_history if r.review_version == chosen_ver), review)

    with st.container(border=True):
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Review status", active_review.overall_status.replace("_", " ").capitalize())
        m2.metric("Review version", f"v{active_review.review_version}")
        m3.metric("Proposal version", f"v{active_review.proposal_version}")
        m4.metric("Correction cycle", f"{active_review.correction_cycle} / 2")

        if draft_versions:
            st.caption("Persisted draft versions: " + ", ".join(f"v{v}" for v in draft_versions))

        if active_review.critical_gaps:
            with st.expander(f"Critical gaps ({len(active_review.critical_gaps)})", expanded=True):
                for gap in active_review.critical_gaps:
                    st.error(gap)

        if active_review.warnings:
            with st.expander(f"Warnings ({len(active_review.warnings)})", expanded=False):
                for w in active_review.warnings:
                    st.warning(w)

        if active_review.contradiction_findings:
            with st.expander(
                f"Contradictions ({len(active_review.contradiction_findings)})", expanded=False
            ):
                for cf in active_review.contradiction_findings:
                    st.text(f"• {cf}")

        if active_review.correction_requests:
            with st.expander(
                f"Correction requests ({len(active_review.correction_requests)})", expanded=False
            ):
                corr_rows = [
                    {
                        "Target": cr.target_id,
                        "Section": cr.affected_section,
                        "Issue": cr.issue,
                        "Required correction": cr.required_correction,
                    }
                    for cr in active_review.correction_requests
                ]
                st.dataframe(
                    pd.DataFrame(corr_rows),
                    width="stretch",
                    hide_index=True,
                    alt="Compliance correction requests",
                )

    if active_review.requirement_reviews:
        st.markdown("**Requirement coverage**")
        req_rows = [
            {
                "Req ID": rr.requirement_id,
                "Priority": rr.priority,
                "Page": rr.source_page or "—",
                "Approved Status": rr.approved_status,
                "Coverage": rr.coverage_status,
                "Sections": ", ".join(rr.proposal_sections),
                "Gaps": "; ".join(rr.gaps),
            }
            for rr in active_review.requirement_reviews
        ]
        st.dataframe(
            pd.DataFrame(req_rows),
            width="stretch",
            hide_index=True,
            alt="Requirement coverage audit",
        )

    if active_review.claim_reviews:
        st.markdown("**Evidence & claim verification**")
        clm_rows = [
            {
                "Claim ID": cr.claim_id,
                "Section": cr.proposal_section,
                "Status": cr.verification_status,
                "Evidence": ", ".join(cr.evidence_references),
                "Explanation": cr.explanation,
            }
            for cr in active_review.claim_reviews
        ]
        st.dataframe(
            pd.DataFrame(clm_rows),
            width="stretch",
            hide_index=True,
            alt="Claim and evidence verification",
        )

    if active_review.financial_reviews:
        st.markdown("**Financial consistency**")
        fin_rows = [
            {
                "Field": fr.field,
                "Proposal": fr.proposal_value or "—",
                "Estimator": fr.estimator_value or "—",
                "Status": fr.status,
                "Explanation": fr.explanation,
            }
            for fr in active_review.financial_reviews
        ]
        st.dataframe(
            pd.DataFrame(fin_rows),
            width="stretch",
            hide_index=True,
            alt="Financial consistency audit",
        )


def _render_checkpoint_2_and_export_section(
    *,
    settings: Any,
    effective_actor: str,
    run: Run,
    draft: ProposalDraft | None,
    review: ComplianceReview | None,
    cp2_approval: ProposalApprovalRecord | None,
    approval_history: list[ProposalApprovalRecord],
    exports: list[ProposalExportRecord],
    snapshot: WorkflowSnapshot,
) -> None:
    st.subheader("Checkpoint 2: Human approval & DOCX export")
    st.caption(
        "Review the 9-section proposal and compliance findings, then approve to generate the "
        "controlled Noorisys DOCX deliverable or reject."
    )

    if draft is None or review is None:
        st.info("Complete Writer drafting and Compliance Review before Checkpoint 2.")
        return

    with st.container(border=True):
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Proposal version", f"v{draft.version}")
        c2.metric("Review status", review.overall_status.replace("_", " ").capitalize())
        c3.metric("Language", format_language(draft.language))
        c4.metric(
            "Checkpoint 2",
            cp2_approval.decision.capitalize() if cp2_approval else "Pending",
        )

    with st.expander("Nine-section proposal preview", expanded=False):
        sec_map = {s.section_key: s for s in draft.sections}
        chosen_sec = st.selectbox(
            "Section",
            options=[s.section_key for s in draft.sections],
            format_func=lambda k: f"{sec_map[k].section_order}. {sec_map[k].title}",
            key=f"ws_cp2_preview_sec_{run.id}_{draft.version}",
        )
        sec = sec_map[chosen_sec]
        st.markdown(f"### {sec.section_order}. {sec.title}")
        st.markdown(sec.content)
        if sec.requirement_references:
            st.caption("Requirements: " + ", ".join(sec.requirement_references))
        if sec.evidence_references:
            st.caption("Evidence: " + ", ".join(sec.evidence_references))

    eligible_for_decision = review.overall_status in ELIGIBLE_REVIEW_STATUSES
    if eligible_for_decision and snapshot.run_status != "rejected":
        with st.form(f"ws_cp2_decision_form_{run.id}_{draft.version}", enter_to_submit=False):
            comment_input = st.text_area(
                "Approval comment (optional) or rejection reason (required to reject)",
                key=f"ws_cp2_comment_{run.id}_{draft.version}",
            )
            b1, b2 = st.columns(2)
            approve_btn = b1.form_submit_button(
                "Approve & export DOCX",
                type="primary",
                icon=":material/check_circle:",
                width="stretch",
            )
            reject_btn = b2.form_submit_button(
                "Reject proposal",
                icon=":material/cancel:",
                width="stretch",
            )
        if approve_btn:
            try:
                storage = S3Storage(settings)
                with st.spinner("Recording approval and generating controlled DOCX..."):
                    outcome = resume_checkpoint_2(
                        run_id=run.id,
                        decision="approved",
                        actor=effective_actor,
                        comments=comment_input,
                        expected_proposal_version=draft.version,
                        expected_review_version=review.review_version,
                        storage=storage,
                        settings=settings,
                    )
                st.success(f"Approved draft v{outcome.proposal_version} and exported DOCX.")
                st.rerun()
            except Exception as exc:
                st.error(f"Checkpoint 2 approval/export failed: {format_ui_error(exc)}")
        elif reject_btn:
            if not comment_input.strip():
                st.error("A rejection reason is required.")
            else:
                try:
                    storage = S3Storage(settings)
                    resume_checkpoint_2(
                        run_id=run.id,
                        decision="rejected",
                        actor=effective_actor,
                        reason=comment_input,
                        storage=storage,
                        settings=settings,
                    )
                    st.warning("Proposal rejected at Checkpoint 2.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Checkpoint 2 rejection failed: {format_ui_error(exc)}")

    if approval_history:
        with st.expander("Approval history", expanded=False):
            app_rows = [
                {
                    "Decision": a.decision,
                    "Actor": a.actor,
                    "Draft": f"v{a.proposal_version}",
                    "Review": f"v{a.review_version}",
                    "Active": a.is_active,
                    "Comments": a.comments or "",
                }
                for a in approval_history
            ]
            st.dataframe(
                pd.DataFrame(app_rows),
                width="stretch",
                hide_index=True,
                alt="Checkpoint 2 approval history",
            )

    st.markdown("**DOCX export**")
    completed_exports = [e for e in exports if e.export_status == "completed"]
    if (
        cp2_approval is not None
        and cp2_approval.is_active
        and cp2_approval.decision == "approved"
        and not any(e.approval_id == cp2_approval.approval_id for e in completed_exports)
    ):
        if st.button(
            "Generate DOCX export",
            type="primary",
            icon=":material/description:",
            key=f"ws_retry_export_{run.id}_{cp2_approval.approval_id}",
        ):
            storage = S3Storage(settings)
            run_db_or_stop(
                lambda s: export_approved_proposal(
                    s,
                    run_id=run.id,
                    storage=storage,
                    actor=effective_actor,
                    langfuse_client=get_langfuse_client(settings),
                )
            )
            st.rerun()

    if completed_exports:
        latest_exp = completed_exports[0]
        with st.container(border=True):
            st.write(f"**File:** `{latest_exp.filename}`")
            st.caption(
                f"Template: {latest_exp.template_name} (v{latest_exp.template_version}) · "
                f"Size: {latest_exp.file_size_bytes} bytes · "
                f"SHA-256: `{latest_exp.checksum_sha256[:16]}...`"
            )
            dl_cache_key = f"ws_export_bytes_{latest_exp.export_id}"
            if dl_cache_key not in st.session_state:
                if st.button(
                    "Prepare DOCX download",
                    type="primary",
                    icon=":material/download:",
                    key=f"ws_prepare_dl_{latest_exp.export_id}",
                ):
                    storage = S3Storage(settings)
                    _, dl_bytes = run_db_or_stop(
                        lambda s: get_authorized_export_bytes(
                            s,
                            run_id=run.id,
                            export_id=latest_exp.export_id,
                            storage=storage,
                            actor=effective_actor,
                        )
                    )
                    st.session_state[dl_cache_key] = dl_bytes
                    st.rerun()
            else:
                st.download_button(
                    "Download approved DOCX",
                    data=st.session_state[dl_cache_key],
                    file_name=latest_exp.filename,
                    mime=(
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    ),
                    type="primary",
                    icon=":material/download:",
                    key=f"ws_download_docx_{latest_exp.export_id}",
                )
    else:
        st.info("No final DOCX export exists yet. Human approval is required before export.")


def render_page() -> None:
    """Render the unified Tender Analysis Workspace."""
    st.caption(
        "Unified workspace for tender run progress, LangGraph workflow state, "
        "requirements analysis, Checkpoint 1 review, and parallel research & estimation."
    )

    settings = get_cached_settings()
    auth_actor = require_production_auth(settings, resource_label="Tender Analysis Workspace")
    if not is_database_configured(settings):
        st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
        st.stop()
        return

    if auth_actor:
        effective_actor = auth_actor
    elif settings.app_env == "development":
        effective_actor = st.text_input(
            "Reviewer identity (development mode)",
            value="dev-reviewer@noorisys.local",
            key="ws_dev_actor",
        ).strip()
    else:
        st.error("Authentication is required.", icon=":material/lock:")
        st.stop()
        return

    tenders = run_db_or_stop(lambda s: list_tenders(s, actor=auth_actor, settings=settings)) or []
    if not tenders:
        st.info("No tender documents found. Upload a tender PDF in Document upload first.")
        st.stop()
        return

    requested_run_id = _parse_uuid_param(st.query_params.get("run_id"))
    requested_section = st.query_params.get("section")

    def _load_workspace_bundle(s: Session):
        active_run: Run | None = None
        if requested_run_id is not None:
            active_run = get_run_for_user(
                s, requested_run_id, created_by=auth_actor, settings=settings
            )

        tender_map = {t.id: t for t in tenders}
        default_tender_id = (
            str(active_run.tender_document_id)
            if active_run is not None and active_run.tender_document_id in tender_map
            else str(tenders[0].id)
        )
        return active_run, default_tender_id

    initial_run, default_tender_id = run_db_or_stop(_load_workspace_bundle) or (
        None,
        str(tenders[0].id),
    )

    tender_options = [str(t.id) for t in tenders]
    tender_labels = {t.id: f"{t.title} ({format_language(t.language)})" for t in tenders}
    default_idx = (
        tender_options.index(default_tender_id) if default_tender_id in tender_options else 0
    )

    sel_col1, sel_col2 = st.columns(2)
    selected_tid = sel_col1.selectbox(
        "Tender document",
        options=tender_options,
        index=default_idx,
        format_func=lambda tid: tender_labels.get(UUID(tid), tid),
        key="ws_tender_select",
    )
    tender_uuid = UUID(selected_tid)
    selected_tender = next(t for t in tenders if t.id == tender_uuid)

    tender_runs = (
        run_db_or_stop(
            lambda s: list_runs_for_user(s, created_by=auth_actor, tender_document_id=tender_uuid)
        )
        or []
    )

    selected_run_id: UUID | None = None
    if tender_runs:
        run_ids = [str(r.id) for r in tender_runs]
        run_labels = {
            str(r.id): (
                f"{str(r.id)[:8]} · {r.status.replace('_', ' ').capitalize()} "
                f"(v{r.requirements_version or 1})"
            )
            for r in tender_runs
        }
        preselect_id = (
            str(initial_run.id)
            if initial_run is not None and str(initial_run.id) in run_ids
            else run_ids[0]
        )
        chosen_rid = sel_col2.selectbox(
            "Tender run",
            options=run_ids,
            index=run_ids.index(preselect_id),
            format_func=lambda rid: run_labels.get(rid, rid),
            key=f"ws_run_select_{tender_uuid}",
        )
        selected_run_id = UUID(chosen_rid)
    else:
        sel_col2.info("No runs yet for this tender.")

    if selected_run_id is None:
        _render_requirements_section(
            settings=settings,
            auth_actor=auth_actor,
            tender=selected_tender,
            run=None,
            reqs=[],
            analysis_result=None,
        )
        return

    def _load_full_run_state(s: Session):
        run = get_run_for_user(s, selected_run_id, created_by=auth_actor)
        if run is None:
            return None
        reqs = get_run_requirements(s, run.id)
        analysis_res = load_analysis_result(s, run.id)
        approval = get_checkpoint_1_approval(s, run.id)
        research_res = load_research_result(s, run.id)
        estimate_res = load_estimate_result(s, run.id)
        draft_res = load_proposal_draft(s, run.id)
        draft_versions = list_draft_versions(s, run.id)
        review_res = load_compliance_review(s, run.id)
        review_history = list_compliance_reviews(s, run.id)
        cp2_approval = get_active_proposal_approval(s, run.id)
        cp2_history = list_proposal_approvals(s, run.id)
        exports = list_proposal_exports(s, run.id)
        agent_dur = get_parallel_branch_duration_ms(s, run.id)
        snapshot = get_workflow_snapshot(s, run_id=run.id, actor=auth_actor, settings=settings)
        return (
            run,
            reqs,
            analysis_res,
            approval,
            research_res,
            estimate_res,
            draft_res,
            draft_versions,
            review_res,
            review_history,
            cp2_approval,
            cp2_history,
            exports,
            agent_dur,
            snapshot,
        )

    bundle = run_db_or_stop(_load_full_run_state)
    if bundle is None:
        st.error("Run not found or you do not have permission to view it.", icon=":material/lock:")
        st.stop()
        return

    (
        run,
        reqs,
        analysis_res,
        approval,
        research_res,
        estimate_res,
        draft_res,
        draft_versions,
        review_res,
        review_history,
        cp2_approval,
        cp2_history,
        exports,
        agent_dur,
        wf_snapshot,
    ) = bundle

    # Top Area: Section A (Run overview) + Section B (Live workflow graph) + Active callout
    render_workflow_workspace(wf_snapshot, key_prefix="ws")
    _render_active_stage_callout(wf_snapshot)

    # Main Area: Section selector focused by query param or active workflow stage
    default_section = resolve_default_workspace_section(wf_snapshot, requested_section)
    active_section = st.segmented_control(
        "Workspace section",
        options=list(_SECTION_KEYS),
        default=default_section,
        format_func=lambda k: _SECTION_LABELS[k],
        key=f"ws_section_nav_{run.id}",
    )
    if active_section is None:
        active_section = default_section

    if active_section == "requirements":
        _render_requirements_section(
            settings=settings,
            auth_actor=auth_actor,
            tender=selected_tender,
            run=run,
            reqs=reqs,
            analysis_result=analysis_res,
        )
    elif active_section == "checkpoint_1":
        _render_checkpoint_1_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            reqs=reqs,
            approval=approval,
        )
    elif active_section == "research_estimation":
        _render_research_and_estimation_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            approval=approval,
            research_res=research_res,
            estimate_res=estimate_res,
            agent_duration_ms=agent_dur,
            snapshot=wf_snapshot,
        )
    elif active_section == "proposal_draft":
        _render_proposal_draft_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            draft=draft_res,
            snapshot=wf_snapshot,
        )
    elif active_section == "compliance_review":
        _render_compliance_review_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            draft=draft_res,
            review=review_res,
            review_history=review_history,
            draft_versions=draft_versions,
            snapshot=wf_snapshot,
        )
    else:
        _render_checkpoint_2_and_export_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            draft=draft_res,
            review=review_res,
            cp2_approval=cp2_approval,
            approval_history=cp2_history,
            exports=exports,
            snapshot=wf_snapshot,
        )


render_page()
