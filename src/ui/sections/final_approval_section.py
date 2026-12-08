"""Step 6 & 7: Final Proposal Approval (Checkpoint 2) and DOCX Export."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from src.agents.supervisor import WorkflowSnapshot, resume_checkpoint_2
from src.database.models.run import Run
from src.observability.langfuse_client import get_langfuse_client
from src.schemas.compliance import ComplianceReview
from src.schemas.estimate import EstimateResult
from src.schemas.proposal import ProposalDraft
from src.schemas.proposal_approval import ProposalApprovalRecord, ProposalExportRecord
from src.services.proposal_approval_service import ELIGIBLE_REVIEW_STATUSES
from src.services.proposal_export_service import (
    export_approved_proposal,
    get_authorized_export_bytes,
)
from src.storage.s3 import S3Storage
from src.ui.components.cards import render_info_card
from src.ui.context import format_language, format_ui_error, run_db_or_stop
from src.ui.sections.compliance_section import summarize_compliance


def render_final_approval_section(
    *,
    settings: Any,
    effective_actor: str,
    run: Run,
    tender_name: str,
    draft: ProposalDraft | None,
    review: ComplianceReview | None,
    estimate_res: EstimateResult | None,
    cp2_approval: ProposalApprovalRecord | None,
    approval_history: list[ProposalApprovalRecord],
    exports: list[ProposalExportRecord],
    snapshot: WorkflowSnapshot,
) -> None:
    """Render Stage 6: Final Approval & Document Delivery (Checkpoint 2 + DOCX)."""
    st.subheader("Stage 6 of 6: Final Approval & Document Delivery")
    st.caption(
        "Review the final proposal, compliance coverage, and commercial totals, complete "
        "approval, and download the controlled Noorisys Word (.docx) deliverable."
    )

    if snapshot.run_status == "rejected" or snapshot.current_step == "checkpoint_2_rejected":
        rej = next((a for a in approval_history if a.decision == "rejected"), cp2_approval)
        reason = rej.comments if rej and rej.comments else "Proposal rejected at Final Approval."
        st.error(
            f"Rejected by `{rej.actor}`: {reason}" if rej else reason,
            title="Proposal rejected at Final Approval",
            icon=":material/cancel:",
        )

    if draft is None or review is None:
        st.info("Complete Proposal Draft and Compliance Review before Final Approval.")
        return

    counts = summarize_compliance(review)
    completed_exports = [e for e in exports if e.export_status == "completed"]
    short_ref = f"Run #{str(run.id)[:8].upper()}"

    # A. Final proposal review
    compliance_label = review.overall_status.replace("_", " ").capitalize()
    unresolved_count = counts.not_met + counts.needs_clarification
    commercial_total = f"${estimate_res.total_cost_usd:,.2f}" if estimate_res else "—"
    with st.container(border=True):
        st.markdown("#### Final Review Summary")
        with st.grid(4, min_column_width=185, gap="small"):
            render_info_card(
                "Proposal version",
                f"v{draft.version}",
                secondary=format_language(draft.language),
            )
            render_info_card("Compliance", compliance_label)
            render_info_card(
                "Unresolved gaps",
                str(unresolved_count),
                secondary=(
                    f"Critical gaps: {len(review.critical_gaps)}"
                    if review.critical_gaps
                    else "No critical gaps"
                ),
            )
            render_info_card("Commercial total (USD)", commercial_total)

        if counts.unsupported_claims > 0 or review.critical_gaps:
            st.warning(
                f"There are {len(review.critical_gaps)} critical gap(s) and "
                f"{counts.unsupported_claims} unsupported claim(s) flagged in Compliance Review.",
                icon=":material/warning:",
            )

    with st.expander("Inspect all nine proposal sections", expanded=False):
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

    if approval_history:
        with st.expander("Approval history", expanded=False):
            app_rows = [
                {
                    "Decision": a.decision.capitalize(),
                    "Reviewer": a.actor,
                    "Draft": f"v{a.proposal_version}",
                    "Review": f"v{a.review_version}",
                    "Active": "Yes" if a.is_active else "No",
                    "Notes": a.comments or "",
                }
                for a in approval_history
            ]
            st.dataframe(
                pd.DataFrame(app_rows),
                width="stretch",
                hide_index=True,
                alt="Final approval history",
            )

    # B. Human approval
    eligible_for_decision = review.overall_status in ELIGIBLE_REVIEW_STATUSES
    already_approved = (
        cp2_approval is not None and cp2_approval.is_active and cp2_approval.decision == "approved"
    )

    if (
        eligible_for_decision
        and snapshot.run_status != "rejected"
        and not already_approved
        and not completed_exports
    ):
        with st.container(border=True):
            st.markdown("#### Final Approval Decision")
            with st.form(f"ws_cp2_decision_form_{run.id}_{draft.version}", enter_to_submit=False):
                comment_input = st.text_area(
                    "Approval notes (optional) or rejection reason (required to reject)",
                    key=f"ws_cp2_comment_{run.id}_{draft.version}",
                )
                b1, b2 = st.columns(2)
                approve_btn = b1.form_submit_button(
                    "Approve Final Proposal",
                    type="primary",
                    icon=":material/check_circle:",
                    width="stretch",
                )
                reject_btn = b2.form_submit_button(
                    "Reject Proposal",
                    icon=":material/cancel:",
                    width="stretch",
                )

            if approve_btn:
                try:
                    storage = S3Storage(settings)
                    with st.spinner("Recording final approval and generating Word document..."):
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
                    st.success(f"Approved proposal v{outcome.proposal_version} and generated DOCX.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Final approval failed: {format_ui_error(exc)}")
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
                        st.warning("Proposal rejected at Final Approval.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Rejection failed: {format_ui_error(exc)}")

    # C. Document delivery (integrated DOCX generation & download)
    if completed_exports and cp2_approval is not None and cp2_approval.decision == "approved":
        latest_exp = completed_exports[0]
        generated_str = (
            latest_exp.created_at.strftime("%d/%m/%Y %H:%M UTC")
            if getattr(latest_exp, "created_at", None)
            else "Completed"
        )
        with st.container(border=True):
            st.success(
                f"Your approved proposal for **{tender_name}** is ready to download.",
                title="Document Delivery",
                icon=":material/task_alt:",
            )
            with st.grid(2, min_column_width=260, gap="small"):
                render_info_card(
                    "Tender",
                    tender_name,
                    secondary=f"{short_ref} · Draft v{draft.version}",
                )
                render_info_card(
                    "Language",
                    format_language(draft.language),
                )
                render_info_card(
                    "File name",
                    latest_exp.filename,
                    help_text=latest_exp.filename,
                )
                render_info_card(
                    "Export status",
                    "Completed",
                    secondary=f"Generated: {generated_str}",
                )

            dl_cache_key = f"ws_export_bytes_{latest_exp.export_id}"
            if dl_cache_key not in st.session_state:
                if st.button(
                    "Prepare DOCX Download",
                    type="primary",
                    icon=":material/download:",
                    key=f"ws_prepare_dl_{latest_exp.export_id}",
                ):
                    try:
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
                    except Exception as exc:
                        st.error(f"Download failed: {format_ui_error(exc)}")
            else:
                st.download_button(
                    "Download DOCX",
                    data=st.session_state[dl_cache_key],
                    file_name=latest_exp.filename,
                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    type="primary",
                    icon=":material/download:",
                    key=f"ws_download_docx_{latest_exp.export_id}",
                )
    elif (
        already_approved
        and cp2_approval is not None
        and not any(e.approval_id == cp2_approval.approval_id for e in completed_exports)
    ):
        with st.container(border=True):
            st.info(
                f"Final approval recorded by `{cp2_approval.actor}`. "
                "Generate the Word (.docx) deliverable below.",
                title="Document generation pending",
                icon=":material/description:",
            )
            if st.button(
                "Generate DOCX Export",
                type="primary",
                icon=":material/description:",
                key=f"ws_retry_export_{run.id}_{cp2_approval.approval_id}",
            ):
                try:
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
                except Exception as exc:
                    st.error(f"DOCX export failed: {format_ui_error(exc)}")
    elif snapshot.run_status != "rejected":
        st.caption(
            "Document delivery: Word (.docx) generation and download become available after "
            "Final Approval."
        )
