"""Unified LangGraph StateGraph (Analyst -> CP1 -> Researcher || Estimator -> Join -> Writer)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Literal
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from src.graph.state import RFPWorkflowState

CHECKPOINT_1_ID = "compliance_matrix"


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
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    interrupt_before: Sequence[str] | None = None,
) -> Any:
    """Compile the single unified LangGraph StateGraph through Phase 9 Writer."""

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
    builder.add_edge("writer", END)

    return builder.compile(
        checkpointer=checkpointer,
        interrupt_before=list(interrupt_before) if interrupt_before else None,
    )
