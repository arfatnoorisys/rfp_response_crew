"""Step 5: Compliance Review section."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd
import streamlit as st

from src.agents.supervisor import WorkflowSnapshot, run_phase10_compliance_review
from src.database.models.run import Run
from src.providers.router import ProviderRouter
from src.schemas.compliance import ComplianceReview
from src.schemas.proposal import ProposalDraft
from src.ui.context import format_ui_error


@dataclass(frozen=True, slots=True)
class ComplianceSummaryCounts:
    """Summary counts for Compliance Review display."""

    total_must: int
    met: int
    partly_met: int
    not_met: int
    needs_clarification: int
    unsupported_claims: int
    financial_inconsistencies: int


def summarize_compliance(review: ComplianceReview) -> ComplianceSummaryCounts:
    """Compute Must-requirement coverage and gap counts from ComplianceReview."""
    must_items = [rr for rr in review.requirement_reviews if (rr.priority or "").lower() == "must"]
    all_items = review.requirement_reviews
    return ComplianceSummaryCounts(
        total_must=len(must_items),
        met=sum(1 for rr in all_items if rr.coverage_status.lower() == "covered"),
        partly_met=sum(1 for rr in all_items if rr.coverage_status.lower() == "partially_covered"),
        not_met=sum(1 for rr in all_items if rr.coverage_status.lower() == "not_covered"),
        needs_clarification=sum(
            1 for rr in all_items if rr.coverage_status.lower() == "needs_clarification"
        ),
        unsupported_claims=sum(
            1
            for cr in review.claim_reviews
            if cr.verification_status.lower()
            in {"unsupported", "missing_evidence", "cross_run_mismatch"}
        ),
        financial_inconsistencies=sum(
            1 for fr in review.financial_reviews if fr.status.lower() in {"mismatch", "missing"}
        ),
    )


def render_compliance_section(
    *,
    settings: Any,
    effective_actor: str,
    run: Run,
    draft: ProposalDraft | None,
    review: ComplianceReview | None,
    review_history: list[ComplianceReview],
    snapshot: WorkflowSnapshot,
) -> None:
    """Render Stage 5: Compliance Review with prominent gap visibility."""
    st.subheader("Stage 5 of 6: Compliance Review")
    st.caption(
        "Verify that every mandatory requirement is answered, all claims are backed by "
        "evidence, and commercial figures match the approved estimate."
    )

    if draft is None:
        st.info("Proposal draft must complete before compliance review begins.")
        return

    rev_node = snapshot.nodes["compliance_reviewer"]
    st.caption(
        f"Reviewer status: `{rev_node.status}` · Writer returns used: {run.review_cycles or 0} of 2"
    )

    if rev_node.error_summary:
        st.error(rev_node.error_summary, title="Compliance review error")

    if rev_node.status in {"failed", "retry_required"} and snapshot.run_status != "rejected":
        if st.button(
            "Retry Compliance Review",
            type="primary",
            icon=":material/refresh:",
            key=f"ws_run_review_{run.id}",
        ):
            try:
                router = ProviderRouter.from_settings(settings)
                with st.spinner("Retrying compliance review..."):
                    outcome = run_phase10_compliance_review(
                        run_id=run.id,
                        router=router,
                        actor=effective_actor,
                        settings=settings,
                        force_review=False,
                    )
                st.success(
                    f"Compliance review complete: {outcome.review_status.replace('_', ' ')} "
                    f"(correction attempt {outcome.correction_cycles} of 2)."
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Compliance review failed: {format_ui_error(exc)}")

    if review is None:
        if rev_node.status not in {"failed", "retry_required"}:
            st.info(
                "Compliance Reviewer is checking the proposal draft automatically.",
                icon=":material/sync:",
            )
        return

    active_review = review
    if len(review_history) > 1:
        chosen_ver = st.selectbox(
            "Review version",
            options=[r.review_version for r in review_history],
            format_func=lambda v: f"Review v{v}",
            key=f"ws_rev_ver_select_{run.id}",
        )
        active_review = next((r for r in review_history if r.review_version == chosen_ver), review)

    counts = summarize_compliance(active_review)
    passed = active_review.overall_status.lower() in {"passed", "passed_with_warnings"}

    status_text = active_review.overall_status.replace("_", " ").capitalize()
    if passed and counts.not_met == 0:
        st.success(
            f"Compliance review outcome: {status_text} (Draft v{active_review.proposal_version}).",
            title="Ready for Final Approval",
            icon=":material/verified:",
        )
    else:
        st.warning(
            f"Compliance review outcome: {status_text}. "
            f"Correction attempt {active_review.correction_cycle} of 2.",
            title="Issues identified",
            icon=":material/warning:",
        )

    with st.grid(4, min_column_width=140):
        st.metric("Must requirements", counts.total_must, border=True)
        st.metric("Met", counts.met, border=True)
        st.metric("Partly Met", counts.partly_met, border=True)
        st.metric("Not Met", counts.not_met, border=True)

    with st.grid(3, min_column_width=160):
        st.metric("Needs clarification", counts.needs_clarification, border=True)
        st.metric("Unsupported claims", counts.unsupported_claims, border=True)
        st.metric("Financial inconsistencies", counts.financial_inconsistencies, border=True)

    # Never hide Not Met or Needs Clarification items behind collapsed sections
    gap_items = [
        rr
        for rr in active_review.requirement_reviews
        if rr.coverage_status.lower() in {"not_covered", "needs_clarification"}
    ]
    if gap_items or active_review.critical_gaps:
        with st.container(border=True):
            st.markdown("#### :material/error: Unresolved gaps requiring attention")
            for gap in active_review.critical_gaps:
                st.error(gap)
            if gap_items:
                gap_rows = [
                    {
                        "Requirement ID": rr.requirement_id,
                        "Priority": rr.priority.upper(),
                        "Coverage": rr.coverage_status.replace("_", " ").capitalize(),
                        "Gaps": "; ".join(rr.gaps) or "Needs attention",
                    }
                    for rr in gap_items
                ]
                st.dataframe(
                    pd.DataFrame(gap_rows),
                    width="stretch",
                    hide_index=True,
                    alt="Unresolved compliance gaps",
                )

    if active_review.correction_requests:
        with st.container(border=True):
            st.markdown(
                "#### :material/build: Correction requests "
                f"(Attempt {active_review.correction_cycle} of 2)"
            )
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
                alt="Writer correction requests",
            )

    if active_review.requirement_reviews:
        with st.container(border=True):
            st.markdown("#### Requirement-by-requirement coverage")
            req_rows = [
                {
                    "Req ID": rr.requirement_id,
                    "Priority": rr.priority.upper(),
                    "Page": rr.source_page or "—",
                    "Coverage": rr.coverage_status.replace("_", " ").capitalize(),
                    "Proposal Sections": ", ".join(rr.proposal_sections) or "—",
                    "Gaps / Notes": "; ".join(rr.gaps) or "—",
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
        with st.expander(
            f"Evidence & claim verification ({len(active_review.claim_reviews)})",
            expanded=counts.unsupported_claims > 0,
        ):
            clm_rows = [
                {
                    "Claim ID": cr.claim_id,
                    "Section": cr.proposal_section,
                    "Status": cr.verification_status.replace("_", " ").capitalize(),
                    "Evidence": ", ".join(cr.evidence_references) or "None",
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
        with st.expander(
            f"Financial consistency check ({len(active_review.financial_reviews)})",
            expanded=counts.financial_inconsistencies > 0,
        ):
            fin_rows = [
                {
                    "Field": fr.field,
                    "Proposal": fr.proposal_value or "—",
                    "Approved Estimate": fr.estimator_value or "—",
                    "Status": fr.status.replace("_", " ").capitalize(),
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
