"""Unified LangGraph StateGraph (Analyst -> CP1 -> Parallel -> Writer <-> Reviewer -> CP2)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Literal, cast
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
    return "__end__"


def _route_after_writer(state: RFPWorkflowState) -> Literal["compliance_reviewer", "__end__"]:
    if state.get("writer_status") == "completed":
        return "compliance_reviewer"
    return "__end__"


def _route_after_compliance_review(
    state: RFPWorkflowState,
) -> Literal["writer", "human_checkpoint_2", "__end__"]:
    status = state.get("review_status")
    cycle = int(state.get("correction_cycle") or 0)
    if status == "failed" and cycle < MAX_CORRECTION_CYCLES:
        return "writer"
    if status in {"passed", "passed_with_warnings", "needs_human_decision"}:
        return "human_checkpoint_2"
    return "__end__"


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

    def _default_writer_node(_state: RFPWorkflowState) -> dict[str, Any]:
        return {"writer_status": "waiting", "workflow_stage": "phase_8_completed"}

    def _default_cp2_approved(_state: RFPWorkflowState) -> dict[str, Any]:
        return {"workflow_stage": "checkpoint_2_approved"}

    def _default_cp2_rejected(_state: RFPWorkflowState) -> dict[str, Any]:
        return {"workflow_stage": "checkpoint_2_rejected"}

    def _default_docx_export(_state: RFPWorkflowState) -> dict[str, Any]:
        return {"export_status": "waiting", "workflow_stage": "docx_export"}

    builder = StateGraph(RFPWorkflowState)

    def _add(name: str, fn: Callable[[RFPWorkflowState], dict[str, Any]]) -> None:
        builder.add_node(name, cast(Any, fn))

    _add("requirements_analyst", analyze_and_persist_node)
    _add("human_checkpoint_1", human_checkpoint_1)
    _add("checkpoint_1_approved", on_approved_node)
    _add("checkpoint_1_rejected", on_rejected_node)
    _add("researcher", researcher_node)
    _add("estimator", estimator_node)
    _add("join_research_and_estimation", join_node)
    _add("writer", writer_node if writer_node is not None else _default_writer_node)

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
        _add("compliance_reviewer", compliance_reviewer_node)
        _add("human_checkpoint_2", human_checkpoint_2)
        _add(
            "checkpoint_2_approved",
            on_checkpoint_2_approved_node
            if on_checkpoint_2_approved_node is not None
            else _default_cp2_approved,
        )
        _add(
            "checkpoint_2_rejected",
            on_checkpoint_2_rejected_node
            if on_checkpoint_2_rejected_node is not None
            else _default_cp2_rejected,
        )
        _add(
            "docx_export",
            docx_export_node if docx_export_node is not None else _default_docx_export,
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
