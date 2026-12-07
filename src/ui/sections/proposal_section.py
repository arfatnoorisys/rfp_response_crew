"""Step 4: Proposal Draft review section."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from src.agents.supervisor import WorkflowSnapshot, run_phase9_writer
from src.database.models.run import Run
from src.observability.langfuse_client import get_langfuse_client
from src.providers.router import ProviderRouter
from src.schemas.proposal import ProposalDraft
from src.ui.components.cards import render_info_card
from src.ui.context import format_language, format_ui_error


def _execute_writer_action(
    *,
    settings: Any,
    run_id: Any,
    effective_actor: str,
    force_regenerate: bool,
    spinner_label: str,
) -> None:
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
                run_compliance_after_writer=True,
            )
        if outcome.reused_draft:
            st.info("Loaded existing proposal draft.")
        elif outcome.writer_status == "completed":
            ver = outcome.draft.version if outcome.draft else 1
            st.success(f"Generated proposal draft v{ver}.")
        else:
            st.error(outcome.writer_error or "Proposal drafting failed.")
        st.rerun()
    except Exception as exc:
        st.error(f"Proposal generation failed: {format_ui_error(exc)}")


def render_proposal_section(
    *,
    settings: Any,
    effective_actor: str,
    run: Run,
    draft: ProposalDraft | None,
    snapshot: WorkflowSnapshot,
) -> None:
    """Render Step 4: 9-section Proposal Draft review interface."""
    st.subheader("Step 4 of 6: Proposal Draft")
    st.caption(
        "Review all nine sections of the generated proposal draft. Draft content is not "
        "approved for client issue until it passes Compliance Review and Final Approval."
    )

    join_ready = (
        snapshot.nodes["researcher"].status == "completed"
        and snapshot.nodes["estimator"].status == "completed"
    ) or snapshot.nodes["join_research_and_estimation"].status == "completed"
    writer_node = snapshot.nodes["writer"]

    if not join_ready:
        st.info(
            "Complete Requirements Approval and Research & Estimation before drafting "
            "the proposal.",
            icon=":material/lock_clock:",
        )
    else:
        with st.container(horizontal=True):
            if st.button(
                "Generate Proposal Draft" if draft is None else "Resume / Verify Draft",
                type="primary",
                icon=":material/edit_document:",
                key=f"ws_run_writer_{run.id}",
            ):
                _execute_writer_action(
                    settings=settings,
                    run_id=run.id,
                    effective_actor=effective_actor,
                    force_regenerate=False,
                    spinner_label="Drafting 9-section proposal...",
                )
            if draft is not None:
                if st.button(
                    "Regenerate new draft version",
                    icon=":material/refresh:",
                    key=f"ws_regen_writer_{run.id}",
                ):
                    _execute_writer_action(
                        settings=settings,
                        run_id=run.id,
                        effective_actor=effective_actor,
                        force_regenerate=True,
                        spinner_label="Generating new proposal draft version...",
                    )

    if writer_node.error_summary:
        st.error(writer_node.error_summary, title="Drafting error")

    if draft is None:
        st.info("No proposal draft has been generated yet for this run.")
        return

    with st.container(border=True):
        with st.container(horizontal=True):
            st.badge("Draft — Not Yet Approved", color="orange", icon=":material/edit_note:")
            st.badge(f"Version v{draft.version}", color="blue")
            st.badge(format_language(draft.language), color="gray")

        with st.grid(4, min_column_width=175, gap="small"):
            render_info_card(
                "Draft status",
                draft.generation_status.replace("_", " ").capitalize(),
            )
            render_info_card("Sections", str(len(draft.sections)))
            render_info_card("Missing information", str(len(draft.missing_information)))
            render_info_card("Unsupported claims", str(len(draft.unsupported_claims)))

        if draft.unsupported_claims:
            with st.expander(
                f"Unsupported claim warnings ({len(draft.unsupported_claims)})",
                expanded=True,
            ):
                for uc in draft.unsupported_claims:
                    st.warning(f"**[{uc.section_key}]** {uc.claim_text} — {uc.reason}")

        if draft.missing_information:
            with st.expander(
                f"Missing information ({len(draft.missing_information)})",
                expanded=False,
            ):
                for item in draft.missing_information:
                    st.markdown(f"- {item}")

        if draft.warnings:
            with st.expander(f"Draft warnings ({len(draft.warnings)})", expanded=False):
                for w in draft.warnings:
                    st.markdown(f"- {w}")

    # Clean 2-column document review: section navigation on left, readable prose on right
    nav_col, doc_col = st.columns([1.2, 3], gap="medium")
    section_keys = [s.section_key for s in draft.sections]
    section_titles = {s.section_key: f"{s.section_order}. {s.title}" for s in draft.sections}

    with nav_col:
        with st.container(border=True):
            st.markdown("**Proposal sections**")
            selected_key: Any = st.radio(
                "Proposal sections",
                options=section_keys,
                format_func=lambda k: section_titles.get(k, k),
                label_visibility="collapsed",
                key=f"ws_draft_sec_select_{run.id}_{draft.version}",
            )

    selected_sec = next((s for s in draft.sections if s.section_key == selected_key), None)
    with doc_col:
        if selected_sec is not None:
            with st.container(border=True):
                st.markdown(f"### {selected_sec.section_order}. {selected_sec.title}")
                with st.container(horizontal=True):
                    st.badge(selected_sec.status.replace("_", " ").capitalize(), color="blue")
                    st.badge(format_language(selected_sec.language), color="gray")

                if selected_sec.warnings:
                    for w in selected_sec.warnings:
                        st.warning(w)

                st.markdown(selected_sec.content)

                if selected_sec.requirement_references or selected_sec.evidence_references:
                    with st.expander("Source & evidence references", expanded=False):
                        if selected_sec.requirement_references:
                            st.markdown(
                                "**Requirements addressed:** "
                                + ", ".join(
                                    f"`{rid}`" for rid in selected_sec.requirement_references
                                )
                            )
                        if selected_sec.evidence_references:
                            st.markdown(
                                "**Evidence cited:** "
                                + ", ".join(f"`{eid}`" for eid in selected_sec.evidence_references)
                            )
                        if selected_sec.claim_references:
                            claim_rows = [
                                {
                                    "Claim": c.claim_text,
                                    "Evidence": c.evidence_id,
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
