"""Tender Analysis Workspace: business-first guided RFP proposal workflow."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import streamlit as st
from sqlalchemy.orm import Session

from src.agents.supervisor import WorkflowSnapshot, get_workflow_snapshot
from src.database.models.run import Run
from src.services.approval_service import get_checkpoint_1_approval
from src.services.compliance_service import list_compliance_reviews, load_compliance_review
from src.services.estimation_service import load_estimate_result
from src.services.library_queries import list_tenders
from src.services.proposal_approval_service import (
    get_active_proposal_approval,
    list_proposal_approvals,
)
from src.services.proposal_export_service import list_proposal_exports
from src.services.proposal_service import load_proposal_draft
from src.services.requirement_service import (
    get_run_for_user,
    get_run_requirements,
    list_runs_for_user,
    load_analysis_result,
)
from src.services.retrieval import load_research_result
from src.ui.components.action_panel import render_next_action_panel
from src.ui.components.diagnostics_panel import render_advanced_diagnostics
from src.ui.components.workflow_progress import render_status_and_progress
from src.ui.context import (
    format_language,
    get_cached_settings,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
)
from src.ui.sections.compliance_section import render_compliance_section
from src.ui.sections.final_approval_section import render_final_approval_section
from src.ui.sections.proposal_section import render_proposal_section
from src.ui.sections.requirements_section import render_requirements_section
from src.ui.sections.research_estimation_section import render_research_estimation_section

_SECTION_KEYS: tuple[str, ...] = (
    "requirements",
    "checkpoint_1",
    "research_estimation",
    "proposal_draft",
    "compliance_review",
    "checkpoint_2_export",
)

_UI_SECTION_KEYS: tuple[str, ...] = (
    "checkpoint_1",
    "research_estimation",
    "proposal_draft",
    "compliance_review",
    "checkpoint_2_export",
)

_UI_SECTION_LABELS: dict[str, str] = {
    "checkpoint_1": "1. Requirements",
    "research_estimation": "2. Research & Estimation",
    "proposal_draft": "3. Proposal Draft",
    "compliance_review": "4. Compliance Review",
    "checkpoint_2_export": "5. Final Approval & Delivery",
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
        "proposal_draft",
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


def _normalize_ui_section(section: str) -> str:
    if section == "requirements" or section not in _UI_SECTION_KEYS:
        return "checkpoint_1"
    return section


def render_page() -> None:
    """Render the redesigned Tender Analysis Workspace."""
    st.caption(
        "Manage tender requirements, supporting evidence, estimates and proposal approvals "
        "in one place."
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
            value="arfat.noorisys@gmail.com",
            key="ws_dev_actor",
        ).strip()
    else:
        st.error("Authentication is required.", icon=":material/lock:")
        st.stop()
        return

    tenders = run_db_or_stop(lambda s: list_tenders(s, actor=auth_actor, settings=settings)) or []
    if not tenders:
        st.info("No tender documents found. Start by uploading a tender in New Tender.")
        st.stop()
        return

    requested_run_id = _parse_uuid_param(st.query_params.get("run_id"))
    requested_section = st.query_params.get("section")

    def _load_initial(s: Session):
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

    initial_run, default_tender_id = run_db_or_stop(_load_initial) or (
        None,
        str(tenders[0].id),
    )

    tender_options = [str(t.id) for t in tenders]
    tender_labels = {t.id: f"{t.title} ({format_language(t.language)})" for t in tenders}
    default_idx = (
        tender_options.index(default_tender_id) if default_tender_id in tender_options else 0
    )

    with st.container(border=True):
        sel_col1, sel_col2 = st.columns(2)
        selected_tid = sel_col1.selectbox(
            "Tender",
            options=tender_options,
            index=default_idx,
            format_func=lambda tid: tender_labels.get(UUID(tid), tid),
            key="ws_tender_select",
        )
        tender_uuid = UUID(selected_tid)
        selected_tender = next(t for t in tenders if t.id == tender_uuid)

        tender_runs = (
            run_db_or_stop(
                lambda s: list_runs_for_user(
                    s,
                    created_by=auth_actor,
                    tender_document_id=tender_uuid,
                    settings=settings,
                )
            )
            or []
        )

        selected_run_id: UUID | None = None
        if tender_runs:
            run_ids = [str(r.id) for r in tender_runs]
            run_labels = {
                str(r.id): (
                    f"Run #{str(r.id)[:8].upper()} · "
                    f"{r.status.replace('_', ' ').capitalize()} · "
                    f"{r.updated_at.strftime('%d/%m/%Y %H:%M')}"
                )
                for r in tender_runs
            }
            preselect_id = (
                str(initial_run.id)
                if initial_run is not None and str(initial_run.id) in run_ids
                else run_ids[0]
            )
            chosen_rid = sel_col2.selectbox(
                "Analysis run",
                options=run_ids,
                index=run_ids.index(preselect_id),
                format_func=lambda rid: run_labels.get(rid, rid),
                key=f"ws_run_select_{tender_uuid}",
            )
            selected_run_id = UUID(chosen_rid)
            if st.query_params.get("run_id") != chosen_rid:
                st.query_params["run_id"] = chosen_rid
        else:
            sel_col2.info("No analysis runs yet for this tender.")

    if selected_run_id is None:
        render_requirements_section(
            settings=settings,
            auth_actor=auth_actor,
            effective_actor=effective_actor,
            tender=selected_tender,
            run=None,
            reqs=[],
            analysis_result=None,
            approval=None,
        )
        return

    def _load_full_run_state(s: Session):
        run = get_run_for_user(s, selected_run_id, created_by=auth_actor, settings=settings)
        if run is None:
            return None
        reqs = get_run_requirements(s, run.id)
        analysis_res = load_analysis_result(s, run.id)
        approval = get_checkpoint_1_approval(s, run.id)
        research_res = load_research_result(s, run.id)
        estimate_res = load_estimate_result(s, run.id)
        draft_res = load_proposal_draft(s, run.id)
        review_res = load_compliance_review(s, run.id)
        review_history = list_compliance_reviews(s, run.id)
        cp2_approval = get_active_proposal_approval(s, run.id)
        cp2_history = list_proposal_approvals(s, run.id)
        exports = list_proposal_exports(s, run.id)
        snapshot = get_workflow_snapshot(s, run_id=run.id, actor=auth_actor, settings=settings)
        return (
            run,
            reqs,
            analysis_res,
            approval,
            research_res,
            estimate_res,
            draft_res,
            review_res,
            review_history,
            cp2_approval,
            cp2_history,
            exports,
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
        review_res,
        review_history,
        cp2_approval,
        cp2_history,
        exports,
        wf_snapshot,
    ) = bundle

    # 1. Primary status card + 7-stage responsive stepper
    render_status_and_progress(wf_snapshot)

    # 2. One clear next action panel
    nav_key = f"ws_section_nav_{run.id}"
    default_section = _normalize_ui_section(
        resolve_default_workspace_section(wf_snapshot, requested_section)
    )
    if nav_key not in st.session_state:
        st.session_state[nav_key] = default_section

    def _navigate_to_section(target: str) -> None:
        normalized = _normalize_ui_section(target)
        st.session_state[nav_key] = normalized
        st.query_params["section"] = normalized
        st.rerun()

    current_active = _normalize_ui_section(str(st.session_state.get(nav_key, default_section)))
    render_next_action_panel(
        wf_snapshot,
        on_navigate=_navigate_to_section,
        current_section=current_active,
    )

    # 3. Guided section navigation
    active_section = st.segmented_control(
        "Workspace stage",
        options=list(_UI_SECTION_KEYS),
        format_func=lambda k: _UI_SECTION_LABELS[k],
        key=nav_key,
    )
    if active_section is None:
        active_section = default_section

    # 4. Active stage content
    if active_section == "checkpoint_1":
        render_requirements_section(
            settings=settings,
            auth_actor=auth_actor,
            effective_actor=effective_actor,
            tender=selected_tender,
            run=run,
            reqs=reqs,
            analysis_result=analysis_res,
            approval=approval,
        )
    elif active_section == "research_estimation":
        render_research_estimation_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            approval=approval,
            research_res=research_res,
            estimate_res=estimate_res,
            snapshot=wf_snapshot,
        )
    elif active_section == "proposal_draft":
        render_proposal_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            draft=draft_res,
            snapshot=wf_snapshot,
        )
    elif active_section == "compliance_review":
        render_compliance_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            draft=draft_res,
            review=review_res,
            review_history=review_history,
            snapshot=wf_snapshot,
        )
    else:
        render_final_approval_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            tender_name=selected_tender.title,
            draft=draft_res,
            review=review_res,
            estimate_res=estimate_res,
            cp2_approval=cp2_approval,
            approval_history=cp2_history,
            exports=exports,
            snapshot=wf_snapshot,
        )

    # 5. Secondary technical diagnostics (collapsed & role-gated)
    render_advanced_diagnostics(wf_snapshot, settings=settings)


render_page()
