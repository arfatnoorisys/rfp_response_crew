"""Unified LangGraph StateGraph (Analyst -> CP1 -> Parallel -> Writer <-> Reviewer -> CP2)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Literal
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from src.graph.state import RFPWorkflowState

CHECKPOINT_1_ID = "compliance_matrix"
CHECKPOINT_2_ID = "final_proposal"
MAX_CORRECTION_CYCLES = 2


def compute_thread_id(run_id: UUID | str) -> str:
    """Return the deterministic LangGraph thread_id associated with an RFP run."""
    return f"rfp-run-{run_id}"


def _route_after_checkpoint_1(
    state: RFPWorkflowState,
) -> Literal["checkpoint_1_approved", "checkpoint_1_rejected"]:
    decision = state.get("checkpoint_1_decision")
    if decision == "approved":
        return "checkpoint_1_approved"
    if decision == "rejected":
        return "checkpoint_1_rejected"
    raise ValueError(f"Invalid checkpoint_1_decision '{decision}' after resume.")


def _route_after_parallel_join(state: RFPWorkflowState) -> Literal["writer", "__end__"]:
    if state.get("parallel_execution_status") == "completed":
        return "writer"
    return END


def _route_after_writer(state: RFPWorkflowState) -> Literal["compliance_reviewer", "__end__"]:
    if state.get("writer_status") == "completed":
        return "compliance_reviewer"
    return END


def _route_after_compliance_review(
    state: RFPWorkflowState,
) -> Literal["writer", "human_checkpoint_2", "__end__"]:
    status = state.get("review_status")
    cycle = int(state.get("correction_cycle") or 0)
    if status == "failed" and cycle < MAX_CORRECTION_CYCLES:
        return "writer"
    if status in {"passed", "passed_with_warnings", "needs_human_decision"}:
        return "human_checkpoint_2"
    return END


def _route_after_checkpoint_2(
    state: RFPWorkflowState,
) -> Literal["checkpoint_2_approved", "checkpoint_2_rejected"]:
    decision = state.get("checkpoint_2_decision")
    if decision == "approved":
        return "checkpoint_2_approved"
    if decision == "rejected":
        return "checkpoint_2_rejected"
    raise ValueError(f"Invalid checkpoint_2_decision '{decision}' after resume.")


def build_rfp_workflow_graph(
    *,
    analyze_and_persist_node: Callable[[RFPWorkflowState], dict[str, Any]],
    verify_resume_node: Callable[[RFPWorkflowState, Any], dict[str, Any]],
    on_approved_node: Callable[[RFPWorkflowState], dict[str, Any]],
    on_rejected_node: Callable[[RFPWorkflowState], dict[str, Any]],
    researcher_node: Callable[[RFPWorkflowState], dict[str, Any]],
    estimator_node: Callable[[RFPWorkflowState], dict[str, Any]],
    join_node: Callable[[RFPWorkflowState], dict[str, Any]],
    writer_node: Callable[[RFPWorkflowState], dict[str, Any]] | None = None,
    compliance_reviewer_node: Callable[[RFPWorkflowState], dict[str, Any]] | None = None,
    verify_checkpoint_2_resume_node: (
        Callable[[RFPWorkflowState, Any], dict[str, Any]] | None
    ) = None,
    on_checkpoint_2_approved_node: Callable[[RFPWorkflowState], dict[str, Any]] | None = None,
    on_checkpoint_2_rejected_node: Callable[[RFPWorkflowState], dict[str, Any]] | None = None,
    docx_export_node: Callable[[RFPWorkflowState], dict[str, Any]] | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    interrupt_before: Sequence[str] | None = None,
) -> Any:
    """Compile the single unified LangGraph StateGraph across Phases 5-11."""

    def human_checkpoint_1(state: RFPWorkflowState) -> dict[str, Any]:
        resume_payload = interrupt(
            {
                "checkpoint": CHECKPOINT_1_ID,
                "run_id": state["run_id"],
                "tender_document_id": state.get("tender_document_id"),
                "requirements_version": state.get("requirements_version", 1),
                "requirement_count": state.get("requirement_count", 0),
            }
        )
        return verify_resume_node(state, resume_payload)

    def human_checkpoint_2(state: RFPWorkflowState) -> dict[str, Any]:
        resume_payload = interrupt(
            {
                "checkpoint": CHECKPOINT_2_ID,
                "run_id": state["run_id"],
                "proposal_version": state.get("draft_version", 1),
                "review_version": state.get("review_version", 1),
                "review_status": state.get("review_status", "pending"),
            }
        )
        if verify_checkpoint_2_resume_node is not None:
            return verify_checkpoint_2_resume_node(state, resume_payload)
        return {"workflow_stage": "checkpoint_2"}

    builder = StateGraph(RFPWorkflowState)
    builder.add_node("requirements_analyst", analyze_and_persist_node)
    builder.add_node("human_checkpoint_1", human_checkpoint_1)
    builder.add_node("checkpoint_1_approved", on_approved_node)
    builder.add_node("checkpoint_1_rejected", on_rejected_node)
    builder.add_node("researcher", researcher_node)
    builder.add_node("estimator", estimator_node)
    builder.add_node("join_research_and_estimation", join_node)
    builder.add_node(
        "writer",
        writer_node
        if writer_node is not None
        else (lambda _state: {"writer_status": "waiting", "workflow_stage": "phase_8_completed"}),
    )

    builder.add_edge(START, "requirements_analyst")
    builder.add_edge("requirements_analyst", "human_checkpoint_1")
    builder.add_conditional_edges(
        "human_checkpoint_1",
        _route_after_checkpoint_1,
        {
            "checkpoint_1_approved": "checkpoint_1_approved",
            "checkpoint_1_rejected": "checkpoint_1_rejected",
        },
    )
    builder.add_edge("checkpoint_1_rejected", END)
    builder.add_edge("checkpoint_1_approved", "researcher")
    builder.add_edge("checkpoint_1_approved", "estimator")
    builder.add_edge("researcher", "join_research_and_estimation")
    builder.add_edge("estimator", "join_research_and_estimation")
    builder.add_conditional_edges(
        "join_research_and_estimation",
        _route_after_parallel_join,
        {
            "writer": "writer",
            END: END,
        },
    )

    if compliance_reviewer_node is None:
        builder.add_edge("writer", END)
    else:
        builder.add_node("compliance_reviewer", compliance_reviewer_node)
        builder.add_node("human_checkpoint_2", human_checkpoint_2)
        builder.add_node(
            "checkpoint_2_approved",
            on_checkpoint_2_approved_node
            if on_checkpoint_2_approved_node is not None
            else (lambda _state: {"workflow_stage": "checkpoint_2_approved"}),
        )
        builder.add_node(
            "checkpoint_2_rejected",
            on_checkpoint_2_rejected_node
            if on_checkpoint_2_rejected_node is not None
            else (lambda _state: {"workflow_stage": "checkpoint_2_rejected"}),
        )
        builder.add_node(
            "docx_export",
            docx_export_node
            if docx_export_node is not None
            else (lambda _state: {"export_status": "waiting", "workflow_stage": "docx_export"}),
        )

        builder.add_conditional_edges(
            "writer",
            _route_after_writer,
            {"compliance_reviewer": "compliance_reviewer", END: END},
        )
        builder.add_conditional_edges(
            "compliance_reviewer",
            _route_after_compliance_review,
            {
                "writer": "writer",
                "human_checkpoint_2": "human_checkpoint_2",
                END: END,
            },
        )
        builder.add_conditional_edges(
            "human_checkpoint_2",
            _route_after_checkpoint_2,
            {
                "checkpoint_2_approved": "checkpoint_2_approved",
                "checkpoint_2_rejected": "checkpoint_2_rejected",
            },
        )
        builder.add_edge("checkpoint_2_rejected", END)
        builder.add_edge("checkpoint_2_approved", "docx_export")
        builder.add_edge("docx_export", END)

    return builder.compile(
        checkpointer=checkpointer,
        interrupt_before=list(interrupt_before) if interrupt_before else None,
    )
