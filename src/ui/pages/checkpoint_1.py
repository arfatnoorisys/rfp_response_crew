"""Page 10: Phase 6 Human Checkpoint 1 — Compliance Matrix Review, Edit & Approval."""

from __future__ import annotations

from uuid import UUID

import pandas as pd
import streamlit as st

from src.agents.supervisor import resume_checkpoint_1
from src.database.session import session_scope
from src.observability.langfuse_client import check_langfuse_status, get_langfuse_client
from src.schemas.requirement import RequirementPriority
from src.services.approval_service import (
    RequirementEdit,
    approve_checkpoint_1,
    get_checkpoint_1_approval,
    reject_checkpoint_1,
    update_run_requirements,
)
from src.services.library_queries import list_tenders
from src.services.requirement_service import get_latest_run_for_tender, get_run_requirements
from src.ui.context import (
    format_language,
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_production_auth,
    run_db_or_stop,
)

_PRIORITY_OPTIONS = [
    RequirementPriority.MUST.value,
    RequirementPriority.SHOULD.value,
    RequirementPriority.INFORMATIONAL.value,
]


def _format_checkpoint_state(
    status: str, current_step: str | None, approval_status: str | None
) -> str:
    if status == "rejected" or approval_status == "rejected":
        return "Rejected"
    if current_step == "checkpoint_1_approved" or approval_status == "approved":
        return "Approved (Resume completed)"
    if status == "awaiting_approval":
        return "Awaiting human review"
    if status == "failed":
        return "Failed"
    if status == "running":
        return "Analysis in progress"
    return status.replace("_", " ").capitalize()


def render_page() -> None:
    """Render the Checkpoint 1 compliance matrix review page."""
    settings = get_cached_settings()
    st.caption(
        "Human Checkpoint 1: review, edit, and approve or reject the extracted compliance matrix "
        "before any downstream proposal work can proceed."
    )

    auth_actor = require_production_auth(
        settings, resource_label="Checkpoint 1 compliance matrix review"
    )
    if not is_database_configured(settings):
        st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
        st.stop()
        return

    if auth_actor:
        effective_actor = auth_actor
        st.caption(f"Authenticated reviewer: `{effective_actor}`")
    elif settings.app_env == "development":
        effective_actor = st.text_input(
            "Reviewer identity (development mode)",
            value="dev-reviewer@noorisys.local",
            key="cp1_dev_actor",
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
        key="cp1_tender_select",
    )
    if not selected_tid:
        st.stop()
        return

    tender_uuid = UUID(selected_tid)
    selected_tender = next((t for t in tenders if t.id == tender_uuid), None)

    latest_run, latest_reqs, latest_approval = run_db_or_stop(
        lambda s: (
            run := get_latest_run_for_tender(s, tender_uuid, created_by=auth_actor),
            get_run_requirements(s, run.id) if run is not None else [],
            get_checkpoint_1_approval(s, run.id) if run is not None else None,
        )
    ) or (None, [], None)

    if latest_run is None:
        st.info(
            "No analysis run recorded yet for this tender. Run Tender requirements analysis first."
        )
        st.stop()
        return

    approval_status = latest_approval.status if latest_approval is not None else None
    ui_state_label = _format_checkpoint_state(
        latest_run.status, latest_run.current_step, approval_status
    )

    must_count = sum(1 for r in latest_reqs if r.priority.lower() == "must")
    should_count = sum(1 for r in latest_reqs if r.priority.lower() == "should")

    with st.container(border=True):
        st.subheader("Run & checkpoint summary")
        r1c1, r1c2, r1c3, r1c4 = st.columns(4)
        r1c1.metric("Run ID", str(latest_run.id)[:8])
        tender_label = selected_tender.title if selected_tender else latest_run.tender_filename
        r1c2.metric("Tender document", tender_label)
        r1c3.metric("Workflow state", ui_state_label)
        r1c4.metric("Matrix version", f"v{latest_run.requirements_version or 1}")

        r2c1, r2c2, r2c3, r2c4 = st.columns(4)
        r2c1.metric("Total requirements", len(latest_reqs))
        r2c2.metric("Must requirements", must_count)
        r2c3.metric("Should requirements", should_count)
        lf_status = check_langfuse_status(settings)
        r2c4.metric(
            "Langfuse tracing", "Ready" if lf_status.authenticated else "Disabled / Unverified"
        )

        thread_label = latest_run.langgraph_thread_id or "pending"
        st.caption(f"Full Run ID: `{latest_run.id}` · Thread ID: `{thread_label}`")

    if latest_run.error_message:
        st.error(latest_run.error_message, title="Run error")

    if latest_approval is not None and latest_approval.status == "approved":
        st.success(
            f"Approved by `{latest_approval.approved_by}` at {latest_approval.approved_at} "
            f"(matrix v{latest_approval.requirements_version}).",
            title="Approved",
        )
    elif latest_approval is not None and latest_approval.status == "rejected":
        rej_msg = (
            latest_approval.rejection_reason or latest_approval.comments or "No reason recorded."
        )
        st.error(
            f"Rejected by `{latest_approval.approved_by}` at {latest_approval.approved_at}: "
            f"{rej_msg}",
            title="Rejected",
        )

    if not latest_reqs:
        st.info("No extracted requirements found for this run.")
        st.stop()

    all_categories = sorted({(r.category or "General") for r in latest_reqs})
    f_col1, f_col2 = st.columns([2, 1])
    selected_categories = f_col1.multiselect(
        "Filter by category",
        options=all_categories,
        default=all_categories,
        key=f"cp1_cat_filter_{latest_run.id}",
    )
    selected_priorities = f_col2.pills(
        "Filter by priority",
        options=_PRIORITY_OPTIONS,
        selection_mode="multi",
        default=_PRIORITY_OPTIONS,
        key=f"cp1_prio_filter_{latest_run.id}",
    )

    filtered_reqs = [
        r
        for r in latest_reqs
        if (r.category or "General") in selected_categories
        and r.priority.lower() in {p.lower() for p in (selected_priorities or _PRIORITY_OPTIONS)}
    ]

    is_locked = latest_run.status == "rejected" or (
        latest_run.status == "completed" and latest_run.current_step == "checkpoint_1_approved"
    )

    st.subheader(f"Compliance matrix ({len(filtered_reqs)} of {len(latest_reqs)} shown)")
    st.caption(
        "Edit requirement descriptions, Must/Should priority, category, or reviewer notes. "
        "Source page references are preserved and cannot be modified here."
    )

    editor_df = pd.DataFrame(
        [
            {
                "Requirement ID": r.requirement_id,
                "Source page": r.source_page,
                "Priority": r.priority.lower()
                if r.priority.lower() in _PRIORITY_OPTIONS
                else "must",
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
        key=f"cp1_matrix_editor_{latest_run.id}_{latest_run.requirements_version}",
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

    def _build_edits_from_df(df: pd.DataFrame) -> list[RequirementEdit]:
        edits: list[RequirementEdit] = []
        for _, row in df.iterrows():
            edits.append(
                RequirementEdit(
                    requirement_id=str(row["Requirement ID"]),
                    text=str(row["Description"]),
                    priority=RequirementPriority(str(row["Priority"]).lower()),
                    category=str(row["Category"]),
                    notes=str(row["Notes"] or ""),
                )
            )
        return edits

    if st.button(
        "Save changes",
        type="secondary",
        icon=":material/save:",
        disabled=is_locked or edited_df.empty,
        width="content",
    ):
        try:
            edits = _build_edits_from_df(edited_df)
            with session_scope() as session:
                new_ver, changed = update_run_requirements(
                    session,
                    run_id=latest_run.id,
                    edits=edits,
                    actor=effective_actor or None,
                )
            if changed:
                st.success(f"Changes saved (matrix v{new_ver}).")
            else:
                st.info("No changes detected.")
            st.rerun()
        except Exception as exc:
            st.error(f"Could not save changes: {format_ui_error(exc)}")

    with st.expander("Flag incorrect source page for manual investigation", expanded=False):
        flag_req_id = st.selectbox(
            "Requirement to flag",
            options=[r.requirement_id for r in latest_reqs],
            key=f"cp1_flag_req_{latest_run.id}",
        )
        flag_note = st.text_input(
            "Source page issue note",
            placeholder="e.g., Referenced page 4, appears on page 5 in annex.",
            key=f"cp1_flag_note_{latest_run.id}",
        )
        if st.button(
            "Flag source page issue",
            icon=":material/flag:",
            disabled=is_locked or not flag_note.strip(),
        ):
            try:
                target = next(r for r in latest_reqs if r.requirement_id == flag_req_id)
                prefix = f"[SOURCE PAGE FLAG] {flag_note.strip()}"
                combined_notes = f"{target.notes}\n{prefix}".strip() if target.notes else prefix
                with session_scope() as session:
                    new_ver, _ = update_run_requirements(
                        session,
                        run_id=latest_run.id,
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
    st.subheader("Checkpoint 1 decision")

    dec_col1, dec_col2 = st.columns(2)

    with dec_col1:
        with st.container(border=True):
            st.markdown("**Approve compliance matrix**")
            approve_comments = st.text_area(
                "Approval comments (optional)",
                key=f"cp1_approve_comments_{latest_run.id}",
                disabled=is_locked,
            )
            if st.button(
                "Approve & resume workflow",
                type="primary",
                icon=":material/check_circle:",
                disabled=is_locked or not effective_actor,
                width="stretch",
            ):
                try:
                    lf_client = get_langfuse_client(settings)
                    edits = _build_edits_from_df(edited_df) if not edited_df.empty else []
                    with st.spinner("Recording approval and resuming LangGraph checkpoint..."):
                        with session_scope() as session:
                            if edits:
                                new_ver, _ = update_run_requirements(
                                    session,
                                    run_id=latest_run.id,
                                    edits=edits,
                                    actor=effective_actor,
                                )
                            else:
                                new_ver = latest_run.requirements_version or 1
                            approve_checkpoint_1(
                                session,
                                run_id=latest_run.id,
                                actor=effective_actor,
                                comments=approve_comments,
                                expected_version=new_ver,
                                langfuse_client=lf_client,
                            )
                            outcome = resume_checkpoint_1(
                                session,
                                run_id=latest_run.id,
                                decision="approved",
                                actor=effective_actor,
                                settings=settings,
                                langfuse_client=lf_client,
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
                key=f"cp1_reject_reason_{latest_run.id}",
                disabled=is_locked,
            )
            if st.button(
                "Reject matrix",
                type="secondary",
                icon=":material/cancel:",
                disabled=is_locked or not effective_actor or not reject_reason.strip(),
                width="stretch",
            ):
                try:
                    lf_client = get_langfuse_client(settings)
                    with st.spinner("Recording rejection and stopping workflow..."):
                        with session_scope() as session:
                            reject_checkpoint_1(
                                session,
                                run_id=latest_run.id,
                                actor=effective_actor,
                                reason=reject_reason,
                                langfuse_client=lf_client,
                            )
                            resume_checkpoint_1(
                                session,
                                run_id=latest_run.id,
                                decision="rejected",
                                actor=effective_actor,
                                settings=settings,
                                langfuse_client=lf_client,
                            )
                    st.warning("Matrix rejected. Downstream execution is blocked.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Rejection failed: {format_ui_error(exc)}")


render_page()
