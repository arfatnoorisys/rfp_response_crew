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
from src.ui.components.diagnostics_panel import render_advanced_diagnostics
from src.ui.components.workflow_progress import (
    render_stage_navigator,
    render_status_and_progress,
)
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
from src.ui.sections.requirements_section import (
    has_unsaved_matrix_edits,
    render_requirements_analysis_section,
    render_requirements_section,
)
from src.ui.sections.research_estimation_section import render_research_estimation_section
from src.ui.workflow_navigation import STAGE_ORDER, build_navigation_state, resolve_active_stage

_SECTION_KEYS: tuple[str, ...] = STAGE_ORDER
_UI_SECTION_KEYS: tuple[str, ...] = STAGE_ORDER


def resolve_default_workspace_section(
    snapshot: WorkflowSnapshot | None,
    requested_section: str | None = None,
) -> str:
    """Return the active workspace section from query param or authoritative workflow state."""
    if requested_section in _SECTION_KEYS:
        return str(requested_section)
    return resolve_active_stage(snapshot)


def _parse_uuid_param(raw: Any) -> UUID | None:
    if not raw:
        return None
    try:
        return UUID(str(raw).strip())
    except ValueError:
        return None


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

    def _navigate_to_section(target: str) -> None:
        if target in _SECTION_KEYS:
            st.query_params["section"] = target
        else:
            st.query_params.pop("section", None)
        st.rerun()

    if selected_run_id is None:
        st.session_state["ws_last_run_id"] = None
        st.query_params.pop("run_id", None)
        st.query_params.pop("section", None)
        no_run_nav = build_navigation_state(None, None)
        render_stage_navigator(
            no_run_nav,
            None,
            run_key=f"no_run_{tender_uuid}",
            on_navigate=_navigate_to_section,
        )
        render_requirements_analysis_section(
            settings=settings,
            auth_actor=auth_actor,
            tender=selected_tender,
            run=None,
            reqs=[],
            analysis_result=None,
            snapshot=None,
        )
        return

    run_changed = st.session_state.get("ws_last_run_id") != str(selected_run_id)
    st.session_state["ws_last_run_id"] = str(selected_run_id)
    if run_changed:
        st.query_params.pop("section", None)
        requested_section = None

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

    # 1. Compact workflow summary & collapsible execution details
    progress = render_status_and_progress(wf_snapshot)

    # 2. Separate UI viewing stage from authoritative workflow execution state
    nav_state = build_navigation_state(
        wf_snapshot,
        progress,
        requested_stage=str(requested_section) if requested_section else None,
        run_changed=run_changed,
    )
    if st.query_params.get("section") != nav_state.viewing_stage:
        st.query_params["section"] = nav_state.viewing_stage

    unsaved_matrix = nav_state.viewing_stage == "checkpoint_1" and has_unsaved_matrix_edits(
        run.id, run.requirements_version
    )
    render_stage_navigator(
        nav_state,
        progress,
        run_key=str(run.id),
        on_navigate=_navigate_to_section,
        has_unsaved_edits=unsaved_matrix,
    )

    # 3. Render content strictly for the validated viewing stage
    if nav_state.viewing_stage == "requirements":
        render_requirements_analysis_section(
            settings=settings,
            auth_actor=auth_actor,
            tender=selected_tender,
            run=run,
            reqs=reqs,
            analysis_result=analysis_res,
            snapshot=wf_snapshot,
        )
    elif nav_state.viewing_stage == "checkpoint_1":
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
    elif nav_state.viewing_stage == "research_estimation":
        render_research_estimation_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            approval=approval,
            research_res=research_res,
            estimate_res=estimate_res,
            snapshot=wf_snapshot,
        )
    elif nav_state.viewing_stage == "proposal_draft":
        render_proposal_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            draft=draft_res,
            snapshot=wf_snapshot,
        )
    elif nav_state.viewing_stage == "compliance_review":
        render_compliance_section(
            settings=settings,
            effective_actor=effective_actor,
            run=run,
            draft=draft_res,
            review=review_res,
            review_history=review_history,
            snapshot=wf_snapshot,
        )
    elif nav_state.viewing_stage == "checkpoint_2_export":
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
