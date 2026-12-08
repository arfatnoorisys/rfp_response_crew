"""Step 1 & 2: Requirements Analysis and Checkpoint 1 Review section."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd
import streamlit as st

from src.agents.supervisor import resume_checkpoint_1, run_phase5_analysis
from src.database.models.approval import Approval
from src.database.models.library_document import LibraryDocument
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.database.session import session_scope
from src.observability.langfuse_client import get_langfuse_client
from src.providers.router import ProviderRouter
from src.schemas.analysis_result import TenderAnalysisResult
from src.schemas.requirement import RequirementPriority
from src.services.approval_service import (
    RequirementEdit,
    approve_checkpoint_1,
    reject_checkpoint_1,
    revise_approved_requirements,
    update_run_requirements,
)
from src.services.retrieval import RetrievalService
from src.storage.s3 import S3Storage
from src.ui.context import format_ui_error

_PRIORITY_OPTIONS: list[str] = [
    RequirementPriority.MUST.value,
    RequirementPriority.SHOULD.value,
    RequirementPriority.INFORMATIONAL.value,
]
_PRIORITY_LABELS: dict[str, str] = {
    "must": "Must (Mandatory)",
    "should": "Should (Recommended)",
    "informational": "Informational",
}


@dataclass(frozen=True, slots=True)
class RequirementSummary:
    """Concise summary counts for the tender requirements matrix."""

    total: int
    must: int
    should: int
    informational: int
    clarification: int
    flagged: int


def summarize_requirements(reqs: list[RequirementORM]) -> RequirementSummary:
    """Compute requirement counts by priority, clarification, and flagged status."""
    return RequirementSummary(
        total=len(reqs),
        must=sum(1 for r in reqs if r.priority.lower() == "must"),
        should=sum(1 for r in reqs if r.priority.lower() == "should"),
        informational=sum(1 for r in reqs if r.priority.lower() == "informational"),
        clarification=sum(1 for r in reqs if r.clarification_required),
        flagged=sum(
            1
            for r in reqs
            if (r.notes or "").strip().startswith("[SOURCE PAGE FLAG]") or r.status == "flagged"
        ),
    )


def filter_requirements(
    reqs: list[RequirementORM],
    *,
    search_query: str = "",
    priority: str = "All",
    category: str = "All",
    review_status: str = "All",
    source_page: str = "All",
) -> list[RequirementORM]:
    """Filter requirements using business-friendly toolbar criteria."""
    q = search_query.strip().lower()
    out: list[RequirementORM] = []
    for r in reqs:
        if priority != "All" and r.priority.lower() != priority.lower():
            continue
        if category != "All" and (r.category or "General") != category:
            continue
        if review_status != "All" and (r.status or "pending").lower() != review_status.lower():
            continue
        if source_page != "All" and str(r.source_page) != source_page:
            continue
        if q:
            hay = f"{r.requirement_id} {r.text} {r.category or ''} {r.notes or ''}".lower()
            if q not in hay:
                continue
        out.append(r)
    return out


def _build_edits_from_df(df: pd.DataFrame) -> list[RequirementEdit]:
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


def has_unsaved_matrix_edits(run_id: Any, requirements_version: int | None) -> bool:
    """Return True if the Stage 2 compliance matrix data_editor has unsaved cell edits."""
    ver = requirements_version or 1
    editor_state = st.session_state.get(f"ws_cp1_editor_{run_id}_{ver}")
    if not isinstance(editor_state, dict):
        return False
    return bool(
        editor_state.get("edited_rows")
        or editor_state.get("added_rows")
        or editor_state.get("deleted_rows")
    )


def render_requirements_analysis_section(
    *,
    settings: Any,
    auth_actor: str | None,
    tender: LibraryDocument,
    run: Run | None,
    reqs: list[RequirementORM],
    analysis_result: TenderAnalysisResult | None,
    snapshot: Any | None = None,
) -> None:
    """Render Stage 1 of 6: Requirements Analysis (read-only extraction & execution view)."""
    st.subheader("Stage 1 of 6: Requirements Analysis")
    st.caption(
        "Extract mandatory and optional requirements from the tender PDF with verified "
        "source page references."
    )

    if run is None:
        st.info(
            "No analysis has been run for this tender yet. Start extraction to build the "
            "compliance matrix."
        )
        if st.button(
            "Start Requirements Analysis",
            type="primary",
            icon=":material/play_arrow:",
            key=f"ws_run_analyst_{tender.id}",
        ):
            try:
                storage = S3Storage(settings)
                router = ProviderRouter.from_settings(settings)
                with st.spinner("Reading tender PDF and extracting requirements..."):
                    with session_scope() as session:
                        outcome = run_phase5_analysis(
                            session,
                            storage=storage,
                            router=router,
                            tender_document_id=tender.id,
                            run_id=None,
                            actor=auth_actor,
                            settings=settings,
                        )
                st.query_params["run_id"] = str(outcome.run_id)
                st.query_params["section"] = "checkpoint_1"
                st.success("Requirements extracted successfully.")
                st.rerun()
            except Exception as exc:
                st.error(f"Analysis failed: {format_ui_error(exc)}")
        return

    analyst_node = snapshot.nodes.get("requirements_analyst") if snapshot is not None else None
    analyst_status = analyst_node.status if analyst_node is not None else run.status

    if analyst_status == "running":
        st.info(
            "Requirements Analyst is currently reading the tender and extracting requirements.",
            icon=":material/sync:",
        )
    elif analyst_status == "failed" and not reqs:
        st.error(
            (analyst_node.error_summary if analyst_node else None)
            or run.error_message
            or "Requirements analysis failed.",
            title="Analysis failed",
            icon=":material/error:",
        )
        if st.button(
            "Retry Requirements Analysis",
            type="primary",
            icon=":material/refresh:",
            key=f"ws_rerun_analyst_s1_{run.id}",
        ):
            try:
                storage = S3Storage(settings)
                router = ProviderRouter.from_settings(settings)
                with st.spinner("Retrying Requirements Analyst..."):
                    with session_scope() as session:
                        run_phase5_analysis(
                            session,
                            storage=storage,
                            router=router,
                            tender_document_id=tender.id,
                            run_id=run.id,
                            actor=auth_actor,
                            settings=settings,
                        )
                st.rerun()
            except Exception as exc:
                st.error(f"Analysis failed: {format_ui_error(exc)}")
        return
    elif reqs:
        st.success(
            f"Extracted {len(reqs)} requirement(s) across "
            f"{len({r.source_page for r in reqs})} source page(s). "
            "Proceed to Stage 2 (Requirements Approval) to review and approve the matrix.",
            title="Requirements analysis complete",
            icon=":material/check_circle:",
        )

    summary = summarize_requirements(reqs)
    pages_covered = sorted({r.source_page for r in reqs})
    with st.grid(5, min_column_width=130):
        st.metric("Analyst status", analyst_status.replace("_", " ").capitalize(), border=True)
        st.metric("Extracted total", summary.total, border=True)
        st.metric("Must (Mandatory)", summary.must, border=True)
        st.metric("Should (Recommended)", summary.should, border=True)
        st.metric("Source pages", len(pages_covered), border=True)

    if analyst_node is not None:
        dur_text = f"{analyst_node.duration_ms} ms" if analyst_node.duration_ms is not None else "—"
        st.caption(
            f"Execution: status `{analyst_node.status}` · Duration: {dur_text} · "
            f"Retries: {analyst_node.retry_count} · Cost: `${analyst_node.cost_usd:.4f}`"
        )

    if analysis_result is not None:
        if analysis_result.suspicious_instructions:
            st.warning(
                f"Detected and ignored {len(analysis_result.suspicious_instructions)} "
                "suspicious instruction(s) in tender text.",
                icon=":material/security:",
            )
        if analysis_result.contradictions:
            with st.expander(
                f"Contradictions needing clarification ({len(analysis_result.contradictions)})",
                expanded=True,
            ):
                for c in analysis_result.contradictions:
                    st.markdown(
                        f"- **{c.requirement_id_a}** (p.{c.source_page_a}) vs "
                        f"**{c.requirement_id_b}** (p.{c.source_page_b}): {c.explanation}"
                    )
        if analysis_result.extraction_warnings:
            with st.expander(
                f"Extraction notices ({len(analysis_result.extraction_warnings)})",
                expanded=False,
            ):
                for w in analysis_result.extraction_warnings:
                    st.caption(f"• {w}")

    if reqs:
        if pages_covered:
            st.caption(
                "Source pages referenced: "
                + ", ".join(f"p.{p}" for p in pages_covered[:30])
                + (" …" if len(pages_covered) > 30 else "")
            )
        rows = [
            {
                "ID": r.requirement_id,
                "Priority": r.priority.upper(),
                "Category": r.category or "General",
                "Page": r.source_page,
                "Description": r.text,
            }
            for r in reqs
        ]
        st.dataframe(
            pd.DataFrame(rows),
            width="stretch",
            hide_index=True,
            alt="Extracted requirements summary",
        )


def render_requirements_section(
    *,
    settings: Any,
    auth_actor: str | None,
    effective_actor: str,
    tender: LibraryDocument,
    run: Run | None,
    reqs: list[RequirementORM],
    analysis_result: TenderAnalysisResult | None,
    approval: Approval | None,
) -> None:
    """Render Stage 2 of 6: Requirements Approval (Checkpoint 1 Review) section."""
    st.subheader("Stage 2 of 6: Requirements Approval")
    st.caption(
        "Check the requirements extracted from the tender. Correct classifications, review "
        "source pages and approve the matrix before research and estimation begin."
    )

    if run is None:
        st.info(
            "No analysis has been run for this tender yet. Start extraction to build the "
            "compliance matrix."
        )
        if st.button(
            "Start Requirements Analysis",
            type="primary",
            icon=":material/play_arrow:",
            key=f"ws_run_analyst_{tender.id}",
        ):
            try:
                storage = S3Storage(settings)
                router = ProviderRouter.from_settings(settings)
                with st.spinner("Reading tender PDF and extracting requirements..."):
                    with session_scope() as session:
                        outcome = run_phase5_analysis(
                            session,
                            storage=storage,
                            router=router,
                            tender_document_id=tender.id,
                            run_id=None,
                            actor=auth_actor,
                            settings=settings,
                        )
                st.query_params["run_id"] = str(outcome.run_id)
                st.success("Requirements extracted successfully.")
                st.rerun()
            except Exception as exc:
                st.error(f"Analysis failed: {format_ui_error(exc)}")
        return

    if approval is not None and approval.status == "approved":
        st.success(
            f"Requirements approved by `{approval.approved_by}` "
            f"(v{approval.requirements_version}).",
            title="Requirements approved",
            icon=":material/check_circle:",
        )
    elif approval is not None and approval.status == "rejected":
        rej_msg = approval.rejection_reason or approval.comments or "No reason recorded."
        st.error(
            f"Rejected by `{approval.approved_by}`: {rej_msg}",
            title="Requirements rejected",
            icon=":material/cancel:",
        )

    summary = summarize_requirements(reqs)
    with st.grid(5, min_column_width=130):
        st.metric("Total requirements", summary.total, border=True)
        st.metric("Must (Mandatory)", summary.must, border=True)
        st.metric("Should (Recommended)", summary.should, border=True)
        st.metric("Informational", summary.informational, border=True)
        st.metric("Needs clarification", summary.clarification + summary.flagged, border=True)

    if analysis_result is not None:
        if analysis_result.suspicious_instructions:
            st.warning(
                f"Detected and ignored {len(analysis_result.suspicious_instructions)} "
                "suspicious instruction(s) in tender text.",
                icon=":material/security:",
            )
        if analysis_result.contradictions:
            with st.expander(
                f"Contradictions needing clarification ({len(analysis_result.contradictions)})",
                expanded=True,
            ):
                for c in analysis_result.contradictions:
                    st.markdown(
                        f"- **{c.requirement_id_a}** (p.{c.source_page_a}) vs "
                        f"**{c.requirement_id_b}** (p.{c.source_page_b}): {c.explanation}"
                    )
        if analysis_result.extraction_warnings:
            with st.expander(
                f"Extraction notices ({len(analysis_result.extraction_warnings)})",
                expanded=False,
            ):
                for w in analysis_result.extraction_warnings:
                    st.caption(f"• {w}")

    if not reqs:
        st.info("No extracted requirements found for this run.")
        if st.button(
            "Re-run Requirements Analysis",
            type="primary",
            icon=":material/refresh:",
            key=f"ws_rerun_analyst_{run.id}",
        ):
            try:
                storage = S3Storage(settings)
                router = ProviderRouter.from_settings(settings)
                with st.spinner("Re-running Requirements Analyst..."):
                    with session_scope() as session:
                        run_phase5_analysis(
                            session,
                            storage=storage,
                            router=router,
                            tender_document_id=tender.id,
                            run_id=run.id,
                            actor=auth_actor,
                            settings=settings,
                        )
                st.rerun()
            except Exception as exc:
                st.error(f"Analysis failed: {format_ui_error(exc)}")
        return

    # Clean filter toolbar with Reset Filters
    all_categories = ["All", *sorted({(r.category or "General") for r in reqs})]
    all_statuses = ["All", *sorted({(r.status or "pending") for r in reqs})]
    all_pages = ["All", *[str(p) for p in sorted({r.source_page for r in reqs})]]

    search_key = f"ws_req_search_{run.id}"
    prio_key = f"ws_req_prio_{run.id}"
    cat_key = f"ws_req_cat_{run.id}"
    stat_key = f"ws_req_stat_{run.id}"
    page_key = f"ws_req_page_{run.id}"

    with st.container(border=True):
        f1, f2, f3, f4, f5, f6 = st.columns([2.2, 1.2, 1.4, 1.2, 1, 1], vertical_alignment="bottom")
        search_val = f1.text_input(
            "Search requirement",
            placeholder="Keyword or ID...",
            key=search_key,
        )
        prio_val = f2.selectbox(
            "Priority",
            options=["All", *_PRIORITY_OPTIONS],
            format_func=lambda p: "All" if p == "All" else _PRIORITY_LABELS.get(p, p),
            key=prio_key,
        )
        cat_val = f3.selectbox("Category", options=all_categories, key=cat_key)
        stat_val = f4.selectbox(
            "Review status",
            options=all_statuses,
            format_func=lambda s: s.replace("_", " ").capitalize(),
            key=stat_key,
        )
        page_val = f5.selectbox("Source page", options=all_pages, key=page_key)
        if f6.button("Reset filters", key=f"ws_req_reset_{run.id}", width="stretch"):
            for k in (search_key, prio_key, cat_key, stat_key, page_key):
                st.session_state.pop(k, None)
            st.rerun()

    filtered_reqs = filter_requirements(
        reqs,
        search_query=search_val,
        priority=prio_val,
        category=cat_val,
        review_status=stat_val,
        source_page=page_val,
    )

    is_locked = run.status == "rejected" or (
        approval is not None
        and approval.status == "approved"
        and run.current_step
        in {
            "checkpoint_1_approved",
            "parallel_research_and_estimation",
            "phase_8_completed",
            "parallel_retry_required",
            "writer",
            "phase_9_completed",
            "compliance_reviewer",
            "checkpoint_2_pending",
            "checkpoint_2_approved",
            "proposal_exported",
        }
    )

    st.caption(f"Showing {len(filtered_reqs)} of {len(reqs)} requirements.")

    editor_df = pd.DataFrame(
        [
            {
                "Requirement ID": r.requirement_id,
                "Priority": (
                    r.priority.lower() if r.priority.lower() in _PRIORITY_OPTIONS else "must"
                ),
                "Category": r.category or "General",
                "Description": r.text,
                "Source": f"Page {r.source_page}",
                "Review status": r.status.replace("_", " ").capitalize(),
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
        disabled=["Requirement ID", "Source", "Review status"] if not is_locked else True,
        column_config={
            "Requirement ID": st.column_config.TextColumn("ID", width="small"),
            "Priority": st.column_config.SelectboxColumn(
                "Priority",
                options=_PRIORITY_OPTIONS,
                required=True,
                width="small",
            ),
            "Category": st.column_config.TextColumn("Category", max_chars=128, required=True),
            "Description": st.column_config.TextColumn("Description", width="large", required=True),
            "Source": st.column_config.TextColumn("Source", width="small"),
            "Review status": st.column_config.TextColumn("Review status", width="small"),
            "Notes": st.column_config.TextColumn("Notes", width="medium"),
        },
        alt="Tender requirements compliance matrix",
    )

    if not is_locked and has_unsaved_matrix_edits(run.id, run.requirements_version):
        u_col, d_col = st.columns([4, 1.2], vertical_alignment="center")
        u_col.warning(
            "You have unsaved compliance matrix edits. Save Changes or Discard edits before "
            "navigating away.",
            icon=":material/warning:",
        )
        if d_col.button(
            "Discard unsaved edits",
            key=f"ws_cp1_discard_{run.id}_{run.requirements_version}",
            width="stretch",
        ):
            st.session_state.pop(f"ws_cp1_editor_{run.id}_{run.requirements_version or 1}", None)
            st.rerun()

    # Focused single-requirement inspector for long descriptions & provenance
    if filtered_reqs:
        with st.expander("Inspect or edit a single requirement in full", expanded=False):
            req_map = {r.requirement_id: r for r in filtered_reqs}
            chosen_id = st.selectbox(
                "Select requirement",
                options=list(req_map.keys()),
                format_func=lambda rid: (
                    f"{rid} ({req_map[rid].priority.upper()} · Page {req_map[rid].source_page})"
                ),
                key=f"ws_req_detail_select_{run.id}",
            )
            detail = req_map[chosen_id]
            with st.container(horizontal=True):
                st.badge(
                    _PRIORITY_LABELS.get(detail.priority.lower(), detail.priority),
                    color="red" if detail.priority.lower() == "must" else "blue",
                )
                st.badge(f"Page {detail.source_page}", color="gray")
                st.badge(detail.status.replace("_", " ").capitalize(), color="gray")

            if detail.source_excerpt:
                st.info(
                    detail.source_excerpt,
                    title=f"Original source context (Page {detail.source_page})",
                )

            with st.form(
                f"ws_req_detail_form_{run.id}_{detail.requirement_id}", enter_to_submit=False
            ):
                d_text = st.text_area("Full requirement text", value=detail.text, height=120)
                dc1, dc2 = st.columns(2)
                d_prio = dc1.selectbox(
                    "Priority",
                    options=_PRIORITY_OPTIONS,
                    index=_PRIORITY_OPTIONS.index(
                        detail.priority.lower()
                        if detail.priority.lower() in _PRIORITY_OPTIONS
                        else "must"
                    ),
                    format_func=lambda p: _PRIORITY_LABELS.get(p, p),
                )
                d_cat = dc2.text_input("Category", value=detail.category or "General")
                d_notes = st.text_area("Review notes / source page flag", value=detail.notes or "")
                save_single = st.form_submit_button(
                    "Save requirement edit",
                    disabled=is_locked,
                    icon=":material/save:",
                )
            if save_single:
                try:
                    with session_scope() as session:
                        new_ver, changed = update_run_requirements(
                            session,
                            run_id=run.id,
                            edits=[
                                RequirementEdit(
                                    requirement_id=detail.requirement_id,
                                    text=d_text,
                                    priority=RequirementPriority(d_prio),
                                    category=d_cat,
                                    notes=d_notes,
                                )
                            ],
                            actor=effective_actor or None,
                        )
                    st.success(
                        f"Saved requirement {detail.requirement_id} (v{new_ver})."
                    ) if changed else st.info("No changes detected.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not save requirement: {format_ui_error(exc)}")

    # Save Changes vs Approve Requirements & Continue vs Reject
    if not is_locked:
        with st.container(border=True):
            st.markdown("### Requirements Decision")
            st.caption(
                "Save your edits as a draft, or approve the matrix to start past-project "
                "research and effort estimation."
            )
            save_col, app_col = st.columns([1, 2], vertical_alignment="bottom")
            if save_col.button(
                "Save Changes",
                type="secondary",
                icon=":material/save:",
                disabled=edited_df.empty,
                width="stretch",
                key=f"ws_cp1_save_{run.id}",
            ):
                try:
                    edits = _build_edits_from_df(edited_df)
                    with session_scope() as session:
                        new_ver, changed = update_run_requirements(
                            session,
                            run_id=run.id,
                            edits=edits,
                            actor=effective_actor or None,
                        )
                    st.success(f"Changes saved (v{new_ver}).") if changed else st.info(
                        "No changes detected."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not save changes: {format_ui_error(exc)}")

            approve_comments = st.text_area(
                "Approval comments (optional)",
                key=f"ws_cp1_approve_comments_{run.id}",
            )
            cp1_lock_key = f"ws_cp1_submitting_{run.id}"
            if app_col.button(
                "Approve Requirements & Continue",
                type="primary",
                icon=":material/check_circle:",
                disabled=not effective_actor or st.session_state.get(cp1_lock_key, False),
                width="stretch",
                key=f"ws_cp1_approve_btn_{run.id}",
            ):
                st.session_state[cp1_lock_key] = True
                try:
                    lf_client = get_langfuse_client(settings)
                    router = ProviderRouter.from_settings(settings)
                    retrieval_svc = RetrievalService(settings=settings)
                    edits = _build_edits_from_df(edited_df) if not edited_df.empty else []
                    with st.spinner(
                        "Saving edits, recording approval, and running research, estimation, "
                        "drafting, and compliance review..."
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
                            resume_checkpoint_1(
                                session,
                                run_id=run.id,
                                decision="approved",
                                actor=effective_actor,
                                settings=settings,
                                langfuse_client=lf_client,
                                router=router,
                                retrieval_service=retrieval_svc,
                                run_writer_after_join=True,
                                run_compliance_after_writer=True,
                            )
                    st.success(
                        "Requirements approved. Research, estimation, drafting, and compliance "
                        "review completed."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Approval failed: {format_ui_error(exc)}")
                finally:
                    st.session_state[cp1_lock_key] = False

            with st.expander("Reject requirements matrix", expanded=False):
                reject_reason = st.text_area(
                    "Rejection reason (required)",
                    key=f"ws_cp1_reject_reason_{run.id}",
                )
                if st.button(
                    "Reject Requirements",
                    type="secondary",
                    icon=":material/cancel:",
                    disabled=not effective_actor or not reject_reason.strip(),
                    key=f"ws_cp1_reject_btn_{run.id}",
                ):
                    try:
                        lf_client = get_langfuse_client(settings)
                        with st.spinner("Recording rejection..."):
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
                        st.warning("Matrix rejected. Downstream stages are blocked.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Rejection failed: {format_ui_error(exc)}")

    elif approval is not None and approval.status == "approved" and run.status != "rejected":
        with st.expander(
            "Revise approved matrix (creates new revision)",
            expanded=False,
            icon=":material/edit_note:",
        ):
            st.warning(
                "Modifying an approved requirements matrix will create a new matrix revision, "
                "invalidate downstream outputs (research, estimation, proposal draft, compliance "
                "review, and final approvals), and require re-approval at Checkpoint 1. "
                "Previous versions and audit history remain preserved.",
                icon=":material/warning:",
            )
            rev_df = st.data_editor(
                editor_df,
                key=f"ws_cp1_rev_editor_{run.id}_{run.requirements_version}",
                hide_index=True,
                width="stretch",
                disabled=["Requirement ID", "Source", "Review status"],
                alt="New revision of approved compliance matrix",
            )
            confirm_rev = st.checkbox(
                "I confirm that creating a new matrix revision will invalidate downstream "
                "outputs and require Checkpoint 1 re-approval.",
                key=f"ws_cp1_rev_confirm_{run.id}_{run.requirements_version}",
            )
            if st.button(
                "Create New Matrix Revision",
                type="primary",
                icon=":material/published_with_changes:",
                disabled=(not effective_actor) or (not confirm_rev) or rev_df.empty,
                key=f"ws_cp1_rev_submit_{run.id}",
            ):
                try:
                    edits = _build_edits_from_df(rev_df)
                    with session_scope() as session:
                        new_ver, changed = revise_approved_requirements(
                            session,
                            run_id=run.id,
                            edits=edits,
                            actor=effective_actor,
                            confirm_invalidation=confirm_rev,
                        )
                    if changed:
                        st.query_params["section"] = "checkpoint_1"
                        st.success(
                            f"Created matrix revision v{new_ver}. Please review and approve "
                            "Checkpoint 1."
                        )
                        st.rerun()
                    else:
                        st.info("No matrix changes detected.")
                except Exception as exc:
                    st.error(f"Could not create revision: {format_ui_error(exc)}")
