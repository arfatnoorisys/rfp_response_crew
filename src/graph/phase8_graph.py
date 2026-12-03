"""Phase 8 LangGraph StateGraph: Approval Gate -> Parallel (Researcher || Estimator) -> Join."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from src.graph.phase6_graph import RFPWorkflowState


class Phase8WorkflowState(RFPWorkflowState, total=False):
    """Extended msgpack-safe LangGraph state for Phase 8 parallel execution."""

    thread_id: str
    approved_requirements_version: int
    research_status: str
    research_error: str | None
    research_evidence_count: int
    estimation_status: str
    estimation_error: str | None
    estimation_total_cost_usd: str | None
    parallel_execution_status: str


def compute_phase8_parallel_thread_id(run_id: UUID | str) -> str:
    """Return deterministic LangGraph thread_id for Phase 8 parallel execution/recovery."""
    return f"rfp-run-{run_id}-phase8"


def build_phase8_parallel_graph(
    *,
    approval_gate_node: Callable[[Phase8WorkflowState], dict[str, Any]],
    researcher_node: Callable[[Phase8WorkflowState], dict[str, Any]],
    estimator_node: Callable[[Phase8WorkflowState], dict[str, Any]],
    join_node: Callable[[Phase8WorkflowState], dict[str, Any]],
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> Any:
    """Compile the Phase 8 parallel subgraph starting from the backend approval gate."""
    builder = StateGraph(Phase8WorkflowState)
    builder.add_node("approval_gate", approval_gate_node)
    builder.add_node("researcher", researcher_node)
    builder.add_node("estimator", estimator_node)
    builder.add_node("join_research_and_estimation", join_node)

    builder.add_edge(START, "approval_gate")
    builder.add_edge("approval_gate", "researcher")
    builder.add_edge("approval_gate", "estimator")
    builder.add_edge("researcher", "join_research_and_estimation")
    builder.add_edge("estimator", "join_research_and_estimation")
    builder.add_edge("join_research_and_estimation", END)

    return builder.compile(checkpointer=checkpointer)
