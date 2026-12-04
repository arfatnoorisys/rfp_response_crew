"""Read-only workflow snapshot projection for the unified Tender Analysis Workspace."""

from __future__ import annotations

import logging
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config import Settings
from src.database.checkpoint import open_checkpointer
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.graph.state import RFPWorkflowState
from src.graph.workflow import build_rfp_workflow_graph, compute_thread_id
from src.observability.langfuse_client import get_run_trace_id, get_run_trace_url
from src.providers.cost_tracker import DEFAULT_RUN_BUDGET_USD, get_run_total_cost
from src.services.approval_service import authorize_run_actor, get_checkpoint_1_approval
from src.services.proposal_approval_service import (
    ELIGIBLE_REVIEW_STATUSES,
    get_active_proposal_approval,
)
from src.services.proposal_export_service import list_proposal_exports
from src.services.proposal_service import resolve_tender_title

_LOGGER = logging.getLogger(__name__)
_DEFAULT_MAX_RUN_STEPS = 40

NodeStatus = Literal[
    "waiting",
    "running",
    "paused",
    "completed",
    "failed",
    "retry_required",
    "not_implemented",
]


@dataclass(frozen=True, slots=True)
class NodeExecutionSnapshot:
    """Live execution snapshot for a single node in the unified LangGraph workflow."""

    node_id: str
    label: str
    agent_name: str
    status: NodeStatus
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: int | None = None
    retry_count: int = 0
    output_summary: str | None = None
    error_summary: str | None = None
    cost_usd: Decimal = Decimal("0")


@dataclass(frozen=True, slots=True)
class WorkflowSnapshot:
    """Authoritative backend workflow state combining LangGraph checkpoint and DB records."""

    run_id: UUID
    thread_id: str
    trace_id: str
    trace_url: str | None
    run_status: str
    current_step: str | None
    workflow_stage: str
    requirements_version: int
    total_cost_usd: Decimal
    budget_usd: Decimal
    total_steps: int
    max_steps: int
    total_duration_ms: int | None
    graph_next: tuple[str, ...]
    is_paused_at_checkpoint_1: bool
    last_updated_at: datetime
    nodes: dict[str, NodeExecutionSnapshot]
    tender_name: str = ""
    language: str = "en"
    started_at: datetime | None = None
    remaining_budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD
    is_paused_at_checkpoint_2: bool = False


def _summarize_steps(
    steps: list[RunStep],
    agent_names: tuple[str, ...],
) -> tuple[datetime | None, datetime | None, int | None, int, Decimal]:
    matched = [s for s in steps if s.agent_name in agent_names]
    if not matched:
        return None, None, None, 0, Decimal("0")
    starts = [s.started_at for s in matched if s.started_at is not None]
    ends = [s.completed_at for s in matched if s.completed_at is not None]
    started_at = min(starts) if starts else None
    completed_at = max(ends) if ends else None
    duration_ms = (
        int((completed_at - started_at).total_seconds() * 1000)
        if started_at is not None and completed_at is not None
        else None
    )
    retries = sum(max(0, (s.attempt_number or 1) - 1) for s in matched)
    cost = sum((Decimal(s.cost_usd or 0) for s in matched), Decimal("0"))
    return started_at, completed_at, duration_ms, retries, cost


def _read_langgraph_state(
    *,
    thread_id: str,
    settings: Settings | None,
    checkpointer: BaseCheckpointSaver[Any] | None,
) -> tuple[tuple[str, ...], bool]:
    """Read actual LangGraph StateSnapshot (next nodes and interrupt flag) safely."""
    try:
        cp_ctx = (
            nullcontext(checkpointer)
            if checkpointer is not None
            else open_checkpointer(settings=settings, setup=True)
        )
        with cp_ctx as active_cp:

            def noop(_s: RFPWorkflowState) -> dict[str, Any]:
                return {}

            def noop_resume(_s: RFPWorkflowState, _p: Any) -> dict[str, Any]:
                return {}

            graph = build_rfp_workflow_graph(
                analyze_and_persist_node=noop,
                verify_resume_node=noop_resume,
                on_approved_node=noop,
                on_rejected_node=noop,
                researcher_node=noop,
                estimator_node=noop,
                join_node=noop,
                writer_node=noop,
                compliance_reviewer_node=noop,
                verify_checkpoint_2_resume_node=noop_resume,
                on_checkpoint_2_approved_node=noop,
                on_checkpoint_2_rejected_node=noop,
                docx_export_node=noop,
                checkpointer=active_cp,
            )
            snapshot = graph.get_state({"configurable": {"thread_id": thread_id}})
            if snapshot is None:
                return (), False
            next_nodes = tuple(snapshot.next) if snapshot.next else ()
            has_interrupt = bool(
                snapshot.tasks and any(getattr(t, "interrupts", None) for t in snapshot.tasks)
            )
            return next_nodes, has_interrupt
    except Exception as exc:
        _LOGGER.debug("Could not read LangGraph checkpoint state (%s).", type(exc).__name__)
        return (), False


def _build_compliance_node_snapshot(run: Run, steps: list[RunStep]) -> NodeExecutionSnapshot:
    c_start, c_end, c_dur, c_retry, c_cost = _summarize_steps(steps, ("compliance_reviewer",))
    r_raw = run.review_status or "pending"
    has_rev = run.compliance_review is not None
    if r_raw in ELIGIBLE_REVIEW_STATUSES and has_rev:
        c_status: NodeStatus = "completed"
        rev_data = run.compliance_review or {}
        c_summary: str | None = (
            f"Review v{rev_data.get('review_version', 1)}: "
            f"{r_raw.replace('_', ' ')} (cycle {run.review_cycles})."
        )
    elif r_raw in {"running", "failed", "retry_required"}:
        c_status = r_raw  # type: ignore[assignment]
        c_summary = None
    else:
        c_status = "waiting"
        c_summary = None
    return NodeExecutionSnapshot(
        node_id="compliance_reviewer",
        label="Compliance Reviewer",
        agent_name="compliance_reviewer",
        status=c_status,
        started_at=c_start,
        completed_at=c_end,
        duration_ms=c_dur,
        retry_count=c_retry,
        output_summary=c_summary,
        error_summary=run.review_error,
        cost_usd=c_cost,
    )


def _build_checkpoint_2_node_snapshot(
    session: Session,
    run: Run,
    *,
    is_paused_cp2: bool,
) -> NodeExecutionSnapshot:
    cp2_approval = get_active_proposal_approval(session, run.id)
    exports = list_proposal_exports(session, run.id)
    completed_export = next((e for e in exports if e.export_status == "completed"), None)
    if cp2_approval is not None and cp2_approval.decision == "rejected":
        status: NodeStatus = "failed"
        summary: str | None = "Rejected at Checkpoint 2."
        err: str | None = cp2_approval.comments or "Proposal rejected."
    elif completed_export is not None:
        status = "completed"
        summary = f"Approved & exported DOCX ({completed_export.filename})."
        err = None
    elif cp2_approval is not None and cp2_approval.decision == "approved":
        status = "completed"
        summary = f"Approved draft v{cp2_approval.proposal_version}; ready for export."
        err = None
    elif is_paused_cp2:
        status = "paused"
        summary = "Paused for Checkpoint 2 human approval."
        err = None
    else:
        status = "waiting"
        summary = None
        err = None
    return NodeExecutionSnapshot(
        node_id="checkpoint_2",
        label="Checkpoint 2 & Export",
        agent_name="supervisor",
        status=status,
        completed_at=completed_export.exported_at if completed_export else None,
        output_summary=summary,
        error_summary=err,
        cost_usd=Decimal("0"),
    )


def get_workflow_snapshot(
    session: Session,
    *,
    run_id: UUID,
    actor: str | None = None,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = _DEFAULT_MAX_RUN_STEPS,
) -> WorkflowSnapshot:
    """Return authoritative workflow state from LangGraph checkpointer and PostgreSQL records."""
    run = session.get(Run, run_id)
    if run is None:
        raise RuntimeError(f"Run {run_id} was not found.")
    if actor or run.created_by:
        authorize_run_actor(run, actor=actor, require_actor=False)

    thread_id = run.langgraph_thread_id or compute_thread_id(run.id)
    trace_id = run.langfuse_trace_id or get_run_trace_id(run.id)
    trace_url = get_run_trace_url(run.id, settings)

    approval = get_checkpoint_1_approval(session, run.id)
    steps = list(
        session.scalars(
            select(RunStep).where(RunStep.run_id == run.id).order_by(RunStep.created_at)
        ).all()
    )
    total_cost = get_run_total_cost(session, run.id)

    graph_next, has_interrupt = _read_langgraph_state(
        thread_id=thread_id,
        settings=settings,
        checkpointer=checkpointer,
    )
    is_paused_cp2 = "human_checkpoint_2" in graph_next or (
        run.current_step == "checkpoint_2_pending" and run.status == "awaiting_approval"
    )
    is_paused_cp1 = not is_paused_cp2 and (
        has_interrupt or "human_checkpoint_1" in graph_next or run.status == "awaiting_approval"
    )

    a_start, a_end, a_dur, a_retry, a_cost = _summarize_steps(
        steps, ("supervisor", "requirements_analyst")
    )
    has_analysis = run.analysis_result is not None
    if has_analysis:
        analyst_status: NodeStatus = "completed"
        req_count = len((run.analysis_result or {}).get("requirements", []))
        analyst_summary: str | None = (
            f"Extracted {req_count} requirements (v{run.requirements_version or 1})."
        )
    elif run.status == "failed" and run.current_step in {None, "requirements_analyst"}:
        analyst_status = "failed"
        analyst_summary = None
    elif run.status == "running" and run.current_step == "requirements_analyst":
        analyst_status = "running"
        analyst_summary = "Extracting pages and classifying requirements."
    else:
        analyst_status = "waiting"
        analyst_summary = None

    approval_status = approval.status if approval is not None else None
    if run.status == "rejected" or approval_status == "rejected":
        cp1_status: NodeStatus = "failed"
        cp1_summary: str | None = "Rejected at Checkpoint 1."
        cp1_error: str | None = (
            approval.rejection_reason if approval else None
        ) or "Matrix rejected."
    elif approval_status == "approved" and not is_paused_cp1:
        cp1_status = "completed"
        cp1_summary = (
            f"Approved v{approval.requirements_version or run.requirements_version}."
            if approval
            else "Approved."
        )
        cp1_error = None
    elif is_paused_cp1:
        cp1_status = "paused"
        cp1_summary = f"Paused for human review (matrix v{run.requirements_version or 1})."
        cp1_error = None
    else:
        cp1_status = "waiting"
        cp1_summary = None
        cp1_error = None

    r_start, r_end, r_dur, r_retry, r_cost = _summarize_steps(steps, ("researcher",))
    r_raw = run.research_status or "pending"
    has_research = run.research_result is not None
    if r_raw == "completed" and has_research:
        r_status: NodeStatus = "completed"
        ev_count = len((run.research_result or {}).get("evidence_items", []))
        r_summary: str | None = f"Retrieved {ev_count} verified evidence item(s)."
    elif r_raw in {"running", "failed", "retry_required"}:
        r_status = r_raw  # type: ignore[assignment]
        r_summary = None
    else:
        r_status = "waiting"
        r_summary = None

    e_start, e_end, e_dur, e_retry, e_cost = _summarize_steps(steps, ("estimator",))
    e_raw = run.estimation_status or "pending"
    has_estimate = run.estimate_result is not None if hasattr(run, "estimate_result") else False
    has_estimate_json = run.estimation_result is not None
    if e_raw == "completed" and (has_estimate_json or has_estimate):
        e_status: NodeStatus = "completed"
        mod_count = len((run.estimation_result or {}).get("modules", []))
        e_summary: str | None = f"Calculated {mod_count} module(s) deterministically."
    elif e_raw in {"running", "failed", "retry_required"}:
        e_status = e_raw  # type: ignore[assignment]
        e_summary = None
    else:
        e_status = "waiting"
        e_summary = None

    p_raw = run.parallel_execution_status or "pending"
    if r_status == "completed" and e_status == "completed":
        join_status: NodeStatus = "completed"
        join_summary: str | None = "Both parallel branches completed and joined."
        join_error: str | None = None
    elif "failed" in (r_status, e_status):
        join_status = "failed"
        join_summary = None
        join_error = run.error_message or "Parallel branch failed."
    elif "retry_required" in (r_status, e_status):
        join_status = "retry_required"
        join_summary = None
        join_error = run.error_message or "Awaiting retry on incomplete branch."
    elif "running" in (r_status, e_status) or p_raw == "running":
        join_status = "running"
        join_summary = "Waiting for Researcher and Estimator branches."
        join_error = None
    else:
        join_status = "waiting"
        join_summary = None
        join_error = None

    w_start, w_end, w_dur, w_retry, w_cost = _summarize_steps(steps, ("writer",))
    w_raw = getattr(run, "writer_status", "pending") or "pending"
    has_draft = getattr(run, "proposal_draft", None) is not None
    if w_raw == "completed" and has_draft:
        w_status: NodeStatus = "completed"
        draft_data = run.proposal_draft or {}
        w_ver = draft_data.get("version", 1)
        w_sec_count = len(draft_data.get("sections", []))
        w_summary: str | None = f"Generated {w_sec_count} sections (draft v{w_ver})."
    elif w_raw in {"running", "failed", "retry_required"}:
        w_status = w_raw  # type: ignore[assignment]
        w_summary = None
    else:
        w_status = "waiting"
        w_summary = None

    nodes = {
        "requirements_analyst": NodeExecutionSnapshot(
            node_id="requirements_analyst",
            label="Requirements Analyst",
            agent_name="requirements_analyst",
            status=analyst_status,
            started_at=a_start,
            completed_at=a_end,
            duration_ms=a_dur,
            retry_count=a_retry,
            output_summary=analyst_summary,
            error_summary=run.error_message if analyst_status == "failed" else None,
            cost_usd=a_cost,
        ),
        "human_checkpoint_1": NodeExecutionSnapshot(
            node_id="human_checkpoint_1",
            label="Checkpoint 1 (Human Gate)",
            agent_name="supervisor",
            status=cp1_status,
            started_at=a_end,
            completed_at=approval.approved_at if approval and cp1_status == "completed" else None,
            retry_count=0,
            output_summary=cp1_summary,
            error_summary=cp1_error,
            cost_usd=Decimal("0"),
        ),
        "researcher": NodeExecutionSnapshot(
            node_id="researcher",
            label="Researcher (Parallel)",
            agent_name="researcher",
            status=r_status,
            started_at=r_start,
            completed_at=r_end,
            duration_ms=r_dur,
            retry_count=r_retry,
            output_summary=r_summary,
            error_summary=run.research_error,
            cost_usd=r_cost,
        ),
        "estimator": NodeExecutionSnapshot(
            node_id="estimator",
            label="Estimator (Parallel)",
            agent_name="estimator",
            status=e_status,
            started_at=e_start,
            completed_at=e_end,
            duration_ms=e_dur,
            retry_count=e_retry,
            output_summary=e_summary,
            error_summary=run.estimation_error,
            cost_usd=e_cost,
        ),
        "join_research_and_estimation": NodeExecutionSnapshot(
            node_id="join_research_and_estimation",
            label="Parallel Join",
            agent_name="supervisor",
            status=join_status,
            started_at=min((t for t in (r_start, e_start) if t is not None), default=None),
            completed_at=(
                max((t for t in (r_end, e_end) if t is not None), default=None)
                if join_status == "completed"
                else None
            ),
            output_summary=join_summary,
            error_summary=join_error,
            cost_usd=Decimal("0"),
        ),
        "writer": NodeExecutionSnapshot(
            node_id="writer",
            label="Writer",
            agent_name="writer",
            status=w_status,
            started_at=w_start,
            completed_at=w_end,
            duration_ms=w_dur,
            retry_count=w_retry,
            output_summary=w_summary,
            error_summary=getattr(run, "writer_error", None),
            cost_usd=w_cost,
        ),
        "compliance_reviewer": _build_compliance_node_snapshot(run, steps),
        "checkpoint_2": _build_checkpoint_2_node_snapshot(
            session, run, is_paused_cp2=is_paused_cp2
        ),
    }

    total_duration_ms: int | None = None
    if run.started_at is not None:
        end_ref = run.completed_at or datetime.now(UTC)
        total_duration_ms = max(0, int((end_ref - run.started_at).total_seconds() * 1000))

    tender_name = resolve_tender_title(session, run)
    remaining_budget = max(Decimal("0"), budget_usd - total_cost)
    if (
        r_status == "running"
        or e_status == "running"
        or run.current_step in {"checkpoint_1_approved", "parallel_research_and_estimation"}
    ):
        workflow_stage = "research_and_estimation"
    elif w_status == "running" or run.current_step in {"writer", "proposal_draft"}:
        workflow_stage = "proposal_draft"
    elif (
        r_status == "completed"
        and e_status == "completed"
        and w_status == "waiting"
        and run.current_step in {None, "checkpoint_1_approved", "parallel_research_and_estimation"}
    ):
        workflow_stage = "phase_8_completed"
    else:
        workflow_stage = run.current_step or run.status
    return WorkflowSnapshot(
        run_id=run.id,
        thread_id=thread_id,
        trace_id=trace_id,
        trace_url=trace_url,
        run_status=run.status,
        current_step=run.current_step,
        workflow_stage=workflow_stage,
        requirements_version=run.requirements_version or 1,
        total_cost_usd=total_cost,
        budget_usd=budget_usd,
        total_steps=len(steps),
        max_steps=max_steps,
        total_duration_ms=total_duration_ms,
        graph_next=graph_next,
        is_paused_at_checkpoint_1=is_paused_cp1,
        last_updated_at=run.updated_at or datetime.now(UTC),
        nodes=nodes,
        tender_name=tender_name,
        language=run.language or "en",
        started_at=run.started_at,
        remaining_budget_usd=remaining_budget,
        is_paused_at_checkpoint_2=is_paused_cp2,
    )
