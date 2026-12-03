"""Phase 6 LangGraph StateGraph: Analysis -> Persist -> Human Checkpoint 1 -> Approved/Rejected."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, TypedDict
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

CHECKPOINT_1_ID = "compliance_matrix"


class RFPWorkflowState(TypedDict, total=False):
    """Typed, msgpack-safe LangGraph state for Phase 6 (IDs and routing metadata only)."""

    run_id: str
    tender_document_id: str
    storage_key: str
    filename: str
    language: str
    requirements_version: int
    requirement_count: int
    checkpoint_1_decision: Literal["approved", "rejected"]
    checkpoint_1_actor: str
    checkpoint_1_requirements_version: int
    workflow_status: str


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


def build_phase6_graph(
    *,
    analyze_and_persist_node: Callable[[RFPWorkflowState], dict[str, Any]],
    verify_resume_node: Callable[[RFPWorkflowState, Any], dict[str, Any]],
    on_approved_node: Callable[[RFPWorkflowState], dict[str, Any]],
    on_rejected_node: Callable[[RFPWorkflowState], dict[str, Any]],
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> Any:
    """Compile the Phase 6 LangGraph StateGraph with durable checkpointing."""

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
    builder.add_node("analyze_and_persist", analyze_and_persist_node)
    builder.add_node("human_checkpoint_1", human_checkpoint_1)
    builder.add_node("checkpoint_1_approved", on_approved_node)
    builder.add_node("checkpoint_1_rejected", on_rejected_node)

    builder.add_edge(START, "analyze_and_persist")
    builder.add_edge("analyze_and_persist", "human_checkpoint_1")
    builder.add_conditional_edges(
        "human_checkpoint_1",
        _route_after_checkpoint_1,
        {
            "checkpoint_1_approved": "checkpoint_1_approved",
            "checkpoint_1_rejected": "checkpoint_1_rejected",
        },
    )
    builder.add_edge("checkpoint_1_approved", END)
    builder.add_edge("checkpoint_1_rejected", END)

    return builder.compile(checkpointer=checkpointer)
