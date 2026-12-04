"""Typed, msgpack-safe LangGraph state schema for the unified RFP Response Crew workflow."""

from __future__ import annotations

from typing import Literal, TypedDict


class RFPWorkflowState(TypedDict, total=False):
    """Single source-of-truth workflow state persisted by LangGraph PostgresSaver.

    All fields are primitive/msgpack-safe values or stable database/storage references.
    Concurrent branches (Researcher and Estimator) write only to their own disjoint keys.
    """

    # Run & thread correlation
    run_id: str
    thread_id: str
    tender_document_id: str
    storage_key: str
    filename: str
    language: str

    # Requirements Analyst & Checkpoint 1 state
    requirements_version: int
    requirement_count: int
    checkpoint_1_decision: Literal["approved", "rejected"]
    checkpoint_1_actor: str
    checkpoint_1_requirements_version: int
    approved_requirements_version: int

    # Researcher branch (disjoint keys for parallel execution)
    research_status: str
    research_error: str | None
    research_evidence_count: int

    # Estimator branch (disjoint keys for parallel execution)
    estimation_status: str
    estimation_error: str | None
    estimation_total_cost_usd: str | None

    # Parallel join, error tracking & overall stage
    parallel_execution_status: str
    error_classification: str | None
    retry_count: int
    workflow_stage: str
    workflow_status: str

    # Writer (Phase 9)
    writer_status: str
    writer_error: str | None
    draft_version: int
    draft_section_count: int

    # Compliance Reviewer (Phase 10)
    review_status: str
    review_error: str | None
    review_version: int
    correction_cycle: int

    # Checkpoint 2 & Export (Phase 11)
    checkpoint_2_decision: Literal["approved", "rejected"]
    checkpoint_2_actor: str
    checkpoint_2_proposal_version: int
    checkpoint_2_review_version: int
    export_status: str
    export_id: str | None
