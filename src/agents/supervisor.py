"""Deterministic Supervisor orchestrating Phase 5/6 via LangGraph and PostgresSaver."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any, Literal
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.agents.analyst import ANALYST_PROMPT_VERSION, analyze_tender_pages
from src.agents.estimator import ESTIMATOR_VERSION, EstimatorError, run_estimator
from src.agents.researcher import RESEARCHER_VERSION, ResearcherError, run_researcher
from src.config import Settings
from src.database.checkpoint import open_checkpointer
from src.database.models.library_document import LibraryDocument
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.database.session import session_scope
from src.graph.phase6_graph import RFPWorkflowState, build_phase6_graph, compute_thread_id
from src.graph.phase8_graph import (
    Phase8WorkflowState,
    build_phase8_parallel_graph,
    compute_phase8_parallel_thread_id,
)
from src.observability.langfuse_client import (
    flush_langfuse,
    get_langfuse_client,
    get_run_trace_id,
    observe_run_stage,
    record_checkpoint_event,
)
from src.providers.base import BudgetExceededError, ProviderError
from src.providers.cost_tracker import (
    DEFAULT_RUN_BUDGET_USD,
    check_run_budget,
    get_completed_step,
    get_run_total_cost,
    record_step_cost,
    reserve_run_step,
)
from src.providers.router import ProviderRouter
from src.schemas.analysis_result import TenderAnalysisResult
from src.schemas.estimate import EstimateResult
from src.schemas.evidence import ResearchResult
from src.services.approval_service import (
    ApprovalRequiredError,
    authorize_run_actor,
    get_checkpoint_1_approval,
    verify_checkpoint_1_approval,
)
from src.services.estimation_service import (
    EstimatorConfigError,
    EstimatorValidationError,
    get_active_estimation_template,
    get_active_rate_card,
    load_estimate_result,
    save_estimate_result,
)
from src.services.pdf_service import (
    PDFExtractionError,
    TenderPDFExtraction,
    load_and_extract_tender_pdf,
)
from src.services.requirement_service import load_analysis_result, save_analysis_result
from src.services.retrieval import RetrievalService, load_research_result, save_research_result
from src.storage.s3 import S3Storage

MAX_RUN_STEPS = 40
_LOGGER = logging.getLogger(__name__)


class SupervisorError(RuntimeError):
    """Base error for deterministic Supervisor orchestration failures."""


class TenderNotFoundError(SupervisorError):
    """Raised when the target tender document does not exist or is not a tender."""


class RunOwnershipError(SupervisorError):
    """Raised when resuming a run that is unassociated or linked to a different tender."""


class MaxStepsExceededError(SupervisorError):
    """Raised when a run reaches the 40-step execution cap."""


def _sanitize_run_error(exc: Exception) -> str:
    """Return a safe user-facing error message without leaking tender text or secrets."""
    if isinstance(exc, BudgetExceededError):
        return "Run reached the USD 3.00 AI budget limit."
    if isinstance(exc, MaxStepsExceededError):
        return f"Run exceeded the maximum allowed {MAX_RUN_STEPS} steps."
    if isinstance(exc, PDFExtractionError):
        return "Tender PDF validation or extraction failed."
    if isinstance(exc, ProviderError):
        return "AI provider request failed; you can safely resume this run."
    if isinstance(exc, ApprovalRequiredError):
        return str(exc)
    if isinstance(exc, (EstimatorConfigError, EstimatorValidationError, EstimatorError)):
        return str(exc)
    if isinstance(exc, ResearcherError):
        return str(exc)
    return f"Workflow failed ({type(exc).__name__})."


@dataclass(frozen=True, slots=True)
class Phase5RunOutcome:
    """Result returned by the Supervisor after Phase 5/6 analysis up to Checkpoint 1."""

    run_id: UUID
    tender_document_id: UUID
    status: str
    analysis_result: TenderAnalysisResult
    total_cost_usd: Decimal
    reused_persisted_result: bool
    thread_id: str | None = None
    trace_id: str | None = None


@dataclass(frozen=True, slots=True)
class Checkpoint1ResumeOutcome:
    """Result returned after resuming the LangGraph workflow at Checkpoint 1."""

    run_id: UUID
    thread_id: str
    trace_id: str
    decision: Literal["approved", "rejected"]
    status: str
    current_step: str | None
    requirements_version: int
    already_settled: bool = False


@dataclass(frozen=True, slots=True)
class Phase8ParallelOutcome:
    """Result returned after Phase 8 parallel Researcher + Estimator execution."""

    run_id: UUID
    thread_id: str
    trace_id: str
    research_status: str
    estimation_status: str
    parallel_execution_status: str
    research_result: ResearchResult | None
    estimate_result: EstimateResult | None
    research_error: str | None
    estimation_error: str | None
    total_cost_usd: Decimal
    reused_research: bool = False
    reused_estimate: bool = False


def compute_research_idempotency_key(
    *,
    run_id: UUID,
    requirements_version: int,
    researcher_version: str = RESEARCHER_VERSION,
) -> str:
    """Build a stable idempotency key for Researcher execution bound to requirements_version."""
    digest = sha256(f"{run_id}:v{requirements_version}:{researcher_version}".encode()).hexdigest()[
        :20
    ]
    return f"researcher:{researcher_version}:v{requirements_version}:{digest}"


def compute_estimation_idempotency_key(
    *,
    run_id: UUID,
    requirements_version: int,
    rate_card_version: int,
    template_version: int,
    estimator_version: str = ESTIMATOR_VERSION,
) -> str:
    """Build a stable idempotency key for Estimator bound to requirements, rate card & template."""
    raw = (
        f"{run_id}:v{requirements_version}:rc{rate_card_version}:"
        f"tpl{template_version}:{estimator_version}"
    ).encode()
    digest = sha256(raw).hexdigest()[:20]
    return (
        f"estimator:{estimator_version}:v{requirements_version}:"
        f"rc{rate_card_version}:tpl{template_version}:{digest}"
    )


def compute_analysis_idempotency_key(
    *,
    tender_document_id: UUID,
    content_hash: str,
    analysis_version: str = ANALYST_PROMPT_VERSION,
) -> str:
    """Build a stable idempotency key for Requirements Analyst execution."""
    raw = f"{tender_document_id}:{content_hash}:{analysis_version}".encode()
    digest = sha256(raw).hexdigest()[:24]
    return f"requirements_analyst:{analysis_version}:{digest}"


def _count_run_steps(session: Session, run_id: UUID) -> int:
    stmt = select(func.count(RunStep.id)).where(RunStep.run_id == run_id)
    return int(session.scalar(stmt) or 0)


def _load_valid_tender(session: Session, tender_document_id: UUID) -> LibraryDocument:
    doc = session.get(LibraryDocument, tender_document_id)
    if doc is None:
        raise TenderNotFoundError(f"Tender document {tender_document_id} was not found.")
    if doc.document_type != "tender":
        raise TenderNotFoundError(
            f"Document {tender_document_id} has type '{doc.document_type}', expected 'tender'."
        )
    return doc


def _checkpointer_context(
    checkpointer: BaseCheckpointSaver[Any] | None,
    settings: Settings | None,
):
    """Return an active checkpointer context (injected for tests, PostgresSaver in prod)."""
    if checkpointer is not None:
        return nullcontext(checkpointer)
    return open_checkpointer(settings=settings, setup=True)


def _initial_graph_state(
    run: Run, tender: LibraryDocument, language_hint: Literal["en", "fr"]
) -> RFPWorkflowState:
    return {
        "run_id": str(run.id),
        "tender_document_id": str(tender.id),
        "storage_key": tender.storage_key,
        "filename": tender.original_filename,
        "language": language_hint,
    }


def _ensure_run_correlation_ids(run: Run) -> tuple[str, str]:
    """Ensure a Run has stable, persisted langgraph_thread_id and langfuse_trace_id."""
    if not run.langgraph_thread_id:
        run.langgraph_thread_id = compute_thread_id(run.id)
    if not run.langfuse_trace_id:
        run.langfuse_trace_id = get_run_trace_id(run.id)
    return run.langgraph_thread_id, run.langfuse_trace_id


def _build_workflow_for_run(
    session: Session,
    *,
    run: Run,
    tender: LibraryDocument | None,
    storage: S3Storage | None,
    router: ProviderRouter | None,
    checkpointer: BaseCheckpointSaver[Any],
    idempotency_key: str | None = None,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = MAX_RUN_STEPS,
    analysis_version: str = ANALYST_PROMPT_VERSION,
    langfuse_client: Any = None,
) -> Any:
    """Build the Phase 6 LangGraph StateGraph bound to this run and checkpointer."""
    language_hint: Literal["en", "fr"] = "fr" if run.language == "fr" else "en"

    def _reserve_or_raise(agent_name: str, step_name: str, key: str) -> None:
        try:
            reserve_run_step(
                session,
                run_id=run.id,
                agent_name=agent_name,
                step_name=step_name,
                idempotency_key=key,
                max_steps=max_steps,
            )
        except ValueError as exc:
            raise MaxStepsExceededError(str(exc)) from exc

    def analyze_and_persist_node(state: RFPWorkflowState) -> dict[str, Any]:
        assert tender is not None and storage is not None and router is not None
        assert idempotency_key is not None

        completed_step = get_completed_step(session, run.id, idempotency_key)
        persisted = load_analysis_result(session, run.id)
        if completed_step is not None and persisted is not None:
            return {
                "requirements_version": run.requirements_version or 1,
                "requirement_count": len(persisted.requirements),
                "workflow_status": "awaiting_approval",
            }

        with observe_run_stage(
            langfuse_client,
            run_id=run.id,
            name="requirements_analyst_stage",
            as_type="agent",
            trace_name=f"rfp_run:{run.id}",
            user_id=run.created_by,
            metadata={
                "agent": "requirements_analyst",
                "workflow_stage": "analysis",
                "language": language_hint,
                "prompt_version": analysis_version,
            },
        ) as stage_obs:
            _reserve_or_raise("supervisor", "extract_pdf", f"{idempotency_key}:extract_pdf")
            extraction: TenderPDFExtraction = load_and_extract_tender_pdf(
                storage,
                document_id=state["tender_document_id"],
                storage_key=state["storage_key"],
                filename=state["filename"],
            )
            record_step_cost(
                session,
                run_id=run.id,
                agent_name="supervisor",
                step_name="extract_pdf",
                idempotency_key=f"{idempotency_key}:extract_pdf",
                status="completed",
                cost_usd=Decimal("0"),
                output_data=extraction.to_metadata_dict(),
            )

            def _before_batch(batch_idx: int, batch_key: str | None) -> None:
                if batch_key:
                    _reserve_or_raise(
                        "requirements_analyst",
                        f"analyze_requirements_batch_{batch_idx}",
                        batch_key,
                    )

            result = analyze_tender_pages(
                tender_document_id=tender.id,
                run_id=run.id,
                pages=extraction.pages,
                router=router,
                language_hint=language_hint,
                extraction_metadata=extraction.to_metadata_dict(),
                extraction_warnings=extraction.warnings,
                session=session,
                idempotency_prefix=idempotency_key,
                before_batch=_before_batch,
                prompt_version=analysis_version,
            )

            with observe_run_stage(
                langfuse_client,
                run_id=run.id,
                name="persist_compliance_matrix",
                as_type="span",
                metadata={
                    "workflow_stage": "persistence",
                    "requirement_count": len(result.requirements),
                    "pages_processed": len(result.pages_processed),
                },
            ):
                save_analysis_result(session, run_id=run.id, result=result)
                _reserve_or_raise("requirements_analyst", "save_compliance_matrix", idempotency_key)
                record_step_cost(
                    session,
                    run_id=run.id,
                    agent_name="requirements_analyst",
                    step_name="save_compliance_matrix",
                    idempotency_key=idempotency_key,
                    status="completed",
                    cost_usd=Decimal("0"),
                    output_data={
                        "requirement_count": len(result.requirements),
                        "contradiction_count": len(result.contradictions),
                        "suspicious_instruction_count": len(result.suspicious_instructions),
                        "pages_processed": result.pages_processed,
                    },
                )

            if stage_obs is not None:
                stage_obs.update(
                    metadata={
                        "status": "completed",
                        "requirement_count": len(result.requirements),
                        "pages_processed": len(result.pages_processed),
                    }
                )

        return {
            "requirements_version": run.requirements_version or 1,
            "requirement_count": len(result.requirements),
            "workflow_status": "awaiting_approval",
        }

    def verify_resume_node(state: RFPWorkflowState, resume_payload: Any) -> dict[str, Any]:
        if not isinstance(resume_payload, dict):
            raise SupervisorError("Invalid Checkpoint 1 resume payload: expected mapping.")
        decision = resume_payload.get("decision")
        actor = str(resume_payload.get("actor") or "").strip()
        if decision not in {"approved", "rejected"}:
            raise SupervisorError(f"Unsupported Checkpoint 1 decision: '{decision}'.")

        if decision == "approved":
            approval = verify_checkpoint_1_approval(
                session,
                run_id=run.id,
                actor=actor or None,
            )
            return {
                "checkpoint_1_decision": "approved",
                "checkpoint_1_actor": approval.approved_by or actor,
                "checkpoint_1_requirements_version": approval.requirements_version
                or (run.requirements_version or 1),
                "workflow_status": "checkpoint_1_approved",
            }

        approval = get_checkpoint_1_approval(session, run.id)
        if run.status != "rejected" and (approval is None or approval.status != "rejected"):
            raise ApprovalRequiredError(
                f"Run {run.id} has no persisted rejection record for Checkpoint 1."
            )
        return {
            "checkpoint_1_decision": "rejected",
            "checkpoint_1_actor": (approval.approved_by if approval else actor) or "",
            "checkpoint_1_requirements_version": run.requirements_version or 1,
            "workflow_status": "rejected",
        }

    def on_approved_node(state: RFPWorkflowState) -> dict[str, Any]:
        run.status = "completed"
        run.current_step = "checkpoint_1_approved"
        run.error_message = None
        run.completed_at = datetime.now(UTC)
        session.flush()
        record_checkpoint_event(
            langfuse_client,
            run_id=run.id,
            event_name="workflow_checkpoint_1_completed",
            user_id=state.get("checkpoint_1_actor") or None,
            metadata={
                "workflow_stage": "checkpoint_1_approved",
                "decision": "approved",
                "requirements_version": state.get("checkpoint_1_requirements_version"),
            },
        )
        return {"workflow_status": "checkpoint_1_approved"}

    def on_rejected_node(state: RFPWorkflowState) -> dict[str, Any]:
        run.status = "rejected"
        run.current_step = "checkpoint_1_rejected"
        if run.completed_at is None:
            run.completed_at = datetime.now(UTC)
        session.flush()
        record_checkpoint_event(
            langfuse_client,
            run_id=run.id,
            event_name="workflow_stopped_rejected",
            user_id=state.get("checkpoint_1_actor") or None,
            level="WARNING",
            status_message="Workflow stopped after Checkpoint 1 rejection.",
            metadata={
                "workflow_stage": "checkpoint_1_rejected",
                "decision": "rejected",
                "requirements_version": state.get("checkpoint_1_requirements_version"),
            },
        )
        return {"workflow_status": "rejected"}

    return build_phase6_graph(
        analyze_and_persist_node=analyze_and_persist_node,
        verify_resume_node=verify_resume_node,
        on_approved_node=on_approved_node,
        on_rejected_node=on_rejected_node,
        checkpointer=checkpointer,
    )


def run_phase5_analysis(
    session: Session,
    *,
    storage: S3Storage,
    router: ProviderRouter,
    tender_document_id: UUID,
    run_id: UUID | None = None,
    run_name: str | None = None,
    actor: str | None = None,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = MAX_RUN_STEPS,
    analysis_version: str = ANALYST_PROMPT_VERSION,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    langfuse_client: Any = None,
) -> Phase5RunOutcome:
    """Execute or safely resume Phase 5/6 analysis up to LangGraph Human Checkpoint 1."""
    tender = _load_valid_tender(session, tender_document_id)
    language_hint: Literal["en", "fr"] = "fr" if tender.language == "fr" else "en"
    lf_client = langfuse_client if langfuse_client is not None else get_langfuse_client(settings)

    if run_id is not None:
        session.execute(select(Run.id).where(Run.id == run_id).with_for_update())
        run = session.get(Run, run_id)
        if run is None:
            raise SupervisorError(f"Run {run_id} was not found.")
        if run.tender_document_id is None:
            raise RunOwnershipError(
                f"Run {run_id} has no associated tender document and cannot be resumed."
            )
        if run.tender_document_id != tender_document_id:
            raise RunOwnershipError(f"Run {run_id} belongs to a different tender document.")
        if actor or run.created_by:
            authorize_run_actor(run, actor=actor, require_actor=False)
        if run.status == "rejected":
            raise SupervisorError(f"Run {run_id} was rejected at Checkpoint 1 and cannot continue.")
    else:
        run = Run(
            name=run_name or f"Analysis: {tender.title}",
            tender_document_id=tender.id,
            created_by=actor.strip() if actor and actor.strip() else None,
            status="pending",
            language=language_hint,
            tender_filename=tender.original_filename,
            tender_storage_key=tender.storage_key,
        )
        session.add(run)
        session.flush()

    thread_id, trace_id = _ensure_run_correlation_ids(run)
    session.flush()

    idempotency_key = compute_analysis_idempotency_key(
        tender_document_id=tender.id,
        content_hash=tender.content_hash,
        analysis_version=analysis_version,
    )

    completed_step = get_completed_step(session, run.id, idempotency_key)
    persisted_result = load_analysis_result(session, run.id)
    if completed_step is not None and persisted_result is not None:
        if run.status in {"pending", "running", "failed"}:
            run.status = "awaiting_approval"
            run.current_step = "checkpoint_1_pending"
            run.error_message = None
            session.flush()
        # Ensure a LangGraph checkpoint exists at human_checkpoint_1 if not already paused there.
        with _checkpointer_context(checkpointer, settings) as active_cp:
            config = {"configurable": {"thread_id": thread_id}}
            if active_cp.get_tuple(config) is None:
                graph = _build_workflow_for_run(
                    session,
                    run=run,
                    tender=tender,
                    storage=storage,
                    router=router,
                    checkpointer=active_cp,
                    idempotency_key=idempotency_key,
                    budget_usd=budget_usd,
                    max_steps=max_steps,
                    analysis_version=analysis_version,
                    langfuse_client=lf_client,
                )
                graph.invoke(_initial_graph_state(run, tender, language_hint), config)
        return Phase5RunOutcome(
            run_id=run.id,
            tender_document_id=tender.id,
            status=run.status,
            analysis_result=persisted_result,
            total_cost_usd=get_run_total_cost(session, run.id),
            reused_persisted_result=True,
            thread_id=thread_id,
            trace_id=trace_id,
        )

    if _count_run_steps(session, run.id) >= max_steps:
        run.status = "failed"
        run.error_message = f"Run exceeded maximum allowed steps ({max_steps})."
        session.flush()
        raise MaxStepsExceededError(run.error_message)

    check_run_budget(session, run.id, budget_usd=budget_usd)

    run.status = "running"
    run.current_step = "requirements_analyst"
    run.error_message = None
    if run.started_at is None:
        run.started_at = datetime.now(UTC)
    session.flush()

    try:
        with _checkpointer_context(checkpointer, settings) as active_cp:
            graph = _build_workflow_for_run(
                session,
                run=run,
                tender=tender,
                storage=storage,
                router=router,
                checkpointer=active_cp,
                idempotency_key=idempotency_key,
                budget_usd=budget_usd,
                max_steps=max_steps,
                analysis_version=analysis_version,
                langfuse_client=lf_client,
            )
            config = {"configurable": {"thread_id": thread_id}}
            graph.invoke(_initial_graph_state(run, tender, language_hint), config)
    except Exception as exc:
        _LOGGER.warning("Phase 6 run %s failed with %s", run.id, type(exc).__name__)
        run.status = "failed"
        run.error_message = _sanitize_run_error(exc)
        run.completed_at = datetime.now(UTC)
        session.flush()
        record_checkpoint_event(
            lf_client,
            run_id=run.id,
            event_name="workflow_failed",
            level="ERROR",
            status_message=type(exc).__name__,
            metadata={"workflow_stage": "requirements_analyst", "error_type": type(exc).__name__},
        )
        flush_langfuse(lf_client)
        raise

    persisted_after = load_analysis_result(session, run.id)
    if persisted_after is None:
        raise SupervisorError(f"Run {run.id} completed analysis without persisted result.")

    run.status = "awaiting_approval"
    run.current_step = "checkpoint_1_pending"
    run.completed_at = None
    run.error_message = None
    session.flush()

    record_checkpoint_event(
        lf_client,
        run_id=run.id,
        event_name="checkpoint_1_reached",
        user_id=run.created_by,
        metadata={
            "workflow_stage": "checkpoint_1_pending",
            "thread_id": thread_id,
            "requirements_version": run.requirements_version or 1,
            "requirement_count": len(persisted_after.requirements),
        },
    )
    flush_langfuse(lf_client)

    return Phase5RunOutcome(
        run_id=run.id,
        tender_document_id=tender.id,
        status=run.status,
        analysis_result=persisted_after,
        total_cost_usd=get_run_total_cost(session, run.id),
        reused_persisted_result=False,
        thread_id=thread_id,
        trace_id=trace_id,
    )


def resume_checkpoint_1(
    session: Session,
    *,
    run_id: UUID,
    decision: Literal["approved", "rejected"],
    actor: str,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    langfuse_client: Any = None,
) -> Checkpoint1ResumeOutcome:
    """Resume the paused LangGraph workflow at Checkpoint 1 using the run's stable thread_id."""
    session.execute(select(Run.id).where(Run.id == run_id).with_for_update())
    run = session.get(Run, run_id)
    if run is None:
        raise SupervisorError(f"Run {run_id} was not found.")

    cleaned_actor = authorize_run_actor(run, actor=actor, require_actor=True)
    if not run.langgraph_thread_id:
        raise SupervisorError(
            f"Run {run_id} has no LangGraph thread_id; cannot resume without an active thread."
        )
    thread_id = run.langgraph_thread_id
    trace_id = run.langfuse_trace_id or get_run_trace_id(run.id)
    lf_client = langfuse_client if langfuse_client is not None else get_langfuse_client(settings)

    if decision == "approved":
        approval = verify_checkpoint_1_approval(session, run_id=run.id, actor=cleaned_actor)
        if run.status == "completed" and run.current_step == "checkpoint_1_approved":
            return Checkpoint1ResumeOutcome(
                run_id=run.id,
                thread_id=thread_id,
                trace_id=trace_id,
                decision="approved",
                status=run.status,
                current_step=run.current_step,
                requirements_version=(
                    approval.requirements_version or (run.requirements_version or 1)
                ),
                already_settled=True,
            )
    else:
        approval = get_checkpoint_1_approval(session, run.id)
        if run.status != "rejected" and (approval is None or approval.status != "rejected"):
            raise ApprovalRequiredError(
                f"Run {run.id} must be rejected via reject_checkpoint_1 before resuming."
            )
        if run.status == "rejected" and run.current_step == "checkpoint_1_rejected":
            # Resume if the graph is still paused at an interrupt so graph state settles.
            pass

    with _checkpointer_context(checkpointer, settings) as active_cp:
        graph = _build_workflow_for_run(
            session,
            run=run,
            tender=None,
            storage=None,
            router=None,
            checkpointer=active_cp,
            langfuse_client=lf_client,
        )
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = graph.get_state(config)
        has_interrupt = bool(
            snapshot
            and snapshot.tasks
            and any(getattr(t, "interrupts", None) for t in snapshot.tasks)
        )
        if not has_interrupt:
            if decision == "rejected" and run.status == "rejected":
                return Checkpoint1ResumeOutcome(
                    run_id=run.id,
                    thread_id=thread_id,
                    trace_id=trace_id,
                    decision="rejected",
                    status=run.status,
                    current_step=run.current_step,
                    requirements_version=run.requirements_version or 1,
                    already_settled=True,
                )
            raise SupervisorError(f"LangGraph thread '{thread_id}' is not paused at Checkpoint 1.")

        with observe_run_stage(
            lf_client,
            run_id=run.id,
            name="workflow_resume_checkpoint_1",
            as_type="span",
            user_id=cleaned_actor,
            metadata={
                "workflow_stage": "resume_checkpoint_1",
                "decision": decision,
                "thread_id": thread_id,
                "requirements_version": run.requirements_version or 1,
            },
        ):
            graph.invoke(
                Command(
                    resume={
                        "decision": decision,
                        "actor": cleaned_actor,
                        "requirements_version": run.requirements_version or 1,
                    }
                ),
                config,
            )

    flush_langfuse(lf_client)
    return Checkpoint1ResumeOutcome(
        run_id=run.id,
        thread_id=thread_id,
        trace_id=trace_id,
        decision=decision,
        status=run.status,
        current_step=run.current_step,
        requirements_version=run.requirements_version or 1,
        already_settled=False,
    )


def get_parallel_branch_duration_ms(session: Session, run_id: UUID) -> int:
    """Return total recorded duration (ms) for Researcher and Estimator steps on a run."""
    stmt = select(RunStep).where(
        RunStep.run_id == run_id,
        RunStep.agent_name.in_(("researcher", "estimator")),
    )
    steps = session.scalars(stmt).all()
    return sum(
        int((step.completed_at - step.started_at).total_seconds() * 1000)
        for step in steps
        if step.started_at and step.completed_at
    )


def _build_phase8_nodes(
    *,
    run_id: UUID,
    actor: str | None,
    session_factory: Callable[[], AbstractContextManager[Session]],
    router: ProviderRouter,
    retrieval_service: RetrievalService,
    budget_usd: Decimal,
    max_steps: int,
    langfuse_client: Any,
    branch_tracker: dict[str, bool],
) -> tuple[
    Callable[[Phase8WorkflowState], dict[str, Any]],
    Callable[[Phase8WorkflowState], dict[str, Any]],
    Callable[[Phase8WorkflowState], dict[str, Any]],
    Callable[[Phase8WorkflowState], dict[str, Any]],
]:
    """Build independent, session-safe LangGraph nodes for Phase 8 parallel execution."""

    def approval_gate_node(state: Phase8WorkflowState) -> dict[str, Any]:
        with session_factory() as s:
            approval = verify_checkpoint_1_approval(s, run_id=run_id, actor=actor)
            run = s.get(Run, run_id)
            if run is None:
                raise SupervisorError(f"Run {run_id} was not found.")
            req_ver = approval.requirements_version or (run.requirements_version or 1)
            run.status = "running"
            run.current_step = "parallel_research_and_estimation"
            run.parallel_execution_status = "running"
            run.error_message = None
            if run.started_at is None:
                run.started_at = datetime.now(UTC)
            s.flush()

        record_checkpoint_event(
            langfuse_client,
            run_id=run_id,
            event_name="phase_8_parallel_started",
            user_id=actor,
            metadata={
                "workflow_stage": "parallel_execution",
                "requirements_version": req_ver,
                "parallel_execution_status": "running",
            },
        )
        return {
            "approved_requirements_version": req_ver,
            "parallel_execution_status": "running",
        }

    def _persist_branch_error(
        *,
        agent_name: str,
        step_name: str,
        idemp_key: str,
        exc: Exception,
    ) -> tuple[str, str]:
        safe_err = _sanitize_run_error(exc)
        branch_status = (
            "retry_required" if isinstance(exc, ProviderError) and exc.retryable else "failed"
        )
        try:
            with session_factory() as err_s:
                if get_completed_step(err_s, run_id, idemp_key) is None:
                    record_step_cost(
                        err_s,
                        run_id=run_id,
                        agent_name=agent_name,
                        step_name=step_name,
                        idempotency_key=idemp_key,
                        status="failed",
                        cost_usd=Decimal("0"),
                        error_message=safe_err,
                    )
                run = err_s.get(Run, run_id)
                if run is not None:
                    if agent_name == "researcher":
                        run.research_status = branch_status
                        run.research_error = safe_err
                    else:
                        run.estimation_status = branch_status
                        run.estimation_error = safe_err
                    err_s.flush()
        except Exception:
            _LOGGER.exception("Failed persisting %s error state for run %s", agent_name, run_id)
        record_checkpoint_event(
            langfuse_client,
            run_id=run_id,
            event_name=f"{agent_name}_branch_failed",
            user_id=actor,
            level="ERROR",
            status_message=type(exc).__name__,
            metadata={"agent": agent_name, f"{agent_name}_status": branch_status},
        )
        return branch_status, safe_err

    def _reserve_branch_or_reuse(
        *,
        agent_name: str,
        step_name: str,
        idemp_key: str,
        check_persisted: Callable[[Session], Any | None],
    ) -> Any | None:
        """Short TX 1: reuse completed result or reserve step and release lock."""
        with session_factory() as prep_s:
            completed = get_completed_step(prep_s, run_id, idemp_key)
            persisted = check_persisted(prep_s)
            if completed is not None and persisted is not None:
                run = prep_s.get(Run, run_id)
                if run is not None:
                    if agent_name == "researcher":
                        run.research_status = "completed"
                        run.research_error = None
                    else:
                        run.estimation_status = "completed"
                        run.estimation_error = None
                    prep_s.flush()
                return persisted

            run = prep_s.get(Run, run_id)
            if run is None:
                raise SupervisorError(f"Run {run_id} was not found.")
            if agent_name == "researcher":
                run.research_status = "running"
                run.research_error = None
            else:
                run.estimation_status = "running"
                run.estimation_error = None
            check_run_budget(prep_s, run_id, budget_usd=budget_usd, lock_row=True)
            try:
                reserve_run_step(
                    prep_s,
                    run_id=run_id,
                    agent_name=agent_name,
                    step_name=step_name,
                    idempotency_key=idemp_key,
                    max_steps=max_steps,
                )
            except ValueError as exc:
                raise MaxStepsExceededError(str(exc)) from exc
            prep_s.flush()
        return None

    def researcher_node(state: Phase8WorkflowState) -> dict[str, Any]:
        req_ver = int(
            state.get("approved_requirements_version") or state.get("requirements_version") or 1
        )
        research_key = compute_research_idempotency_key(
            run_id=run_id,
            requirements_version=req_ver,
        )
        try:
            reused = _reserve_branch_or_reuse(
                agent_name="researcher",
                step_name="researcher_evidence",
                idemp_key=research_key,
                check_persisted=lambda s: (
                    res
                    if (res := load_research_result(s, run_id)) is not None
                    and res.requirements_version == req_ver
                    else None
                ),
            )
            if reused is not None:
                branch_tracker["reused_research"] = True
                return {
                    "research_status": "completed",
                    "research_error": None,
                    "research_evidence_count": len(reused.evidence_items),
                }

            with observe_run_stage(
                langfuse_client,
                run_id=run_id,
                name="researcher_branch",
                as_type="agent",
                trace_name=f"rfp_run:{run_id}",
                user_id=actor,
                metadata={
                    "agent": "researcher",
                    "workflow_stage": "parallel_research",
                    "requirements_version": req_ver,
                },
            ) as branch_obs:
                with session_factory() as exec_s:
                    result = run_researcher(
                        exec_s,
                        run_id=run_id,
                        expected_requirements_version=req_ver,
                        actor=actor,
                        retrieval_service=retrieval_service,
                        router=router,
                        idempotency_key=research_key,
                    )
                    save_research_result(exec_s, run_id=run_id, result=result)
                    if get_completed_step(exec_s, run_id, research_key) is None:
                        record_step_cost(
                            exec_s,
                            run_id=run_id,
                            agent_name="researcher",
                            step_name="researcher_evidence",
                            idempotency_key=research_key,
                            status="completed",
                            cost_usd=Decimal("0"),
                            output_data={
                                "evidence_count": len(result.evidence_items),
                                "matched_document_count": result.matched_document_count,
                            },
                        )
                    run = exec_s.get(Run, run_id)
                    if run is not None:
                        run.research_status = "completed"
                        run.research_error = None
                    exec_s.flush()

                if branch_obs is not None:
                    branch_obs.update(
                        metadata={
                            "research_status": "completed",
                            "evidence_count": len(result.evidence_items),
                            "matched_document_count": result.matched_document_count,
                            "retrieval_duration_ms": result.retrieval_duration_ms,
                        }
                    )
                return {
                    "research_status": "completed",
                    "research_error": None,
                    "research_evidence_count": len(result.evidence_items),
                }
        except Exception as exc:
            _LOGGER.warning("Researcher branch failed for run %s (%s).", run_id, type(exc).__name__)
            branch_status, safe_err = _persist_branch_error(
                agent_name="researcher",
                step_name="researcher_evidence",
                idemp_key=research_key,
                exc=exc,
            )
            return {
                "research_status": branch_status,
                "research_error": safe_err,
                "research_evidence_count": 0,
            }

    def estimator_node(state: Phase8WorkflowState) -> dict[str, Any]:
        req_ver = int(
            state.get("approved_requirements_version") or state.get("requirements_version") or 1
        )
        est_key = f"estimator:{ESTIMATOR_VERSION}:v{req_ver}:unresolved"
        try:
            with session_factory() as cfg_s:
                rate_card = get_active_rate_card(cfg_s)
                template = get_active_estimation_template(cfg_s)
                est_key = compute_estimation_idempotency_key(
                    run_id=run_id,
                    requirements_version=req_ver,
                    rate_card_version=rate_card.version,
                    template_version=template.version,
                )

            reused = _reserve_branch_or_reuse(
                agent_name="estimator",
                step_name="estimator_pricing",
                idemp_key=est_key,
                check_persisted=lambda s: (
                    est
                    if (est := load_estimate_result(s, run_id)) is not None
                    and est.requirements_version == req_ver
                    and est.rate_card_version == rate_card.version
                    and est.estimation_template_version == template.version
                    else None
                ),
            )
            if reused is not None:
                branch_tracker["reused_estimate"] = True
                return {
                    "estimation_status": "completed",
                    "estimation_error": None,
                    "estimation_total_cost_usd": str(reused.total_cost_usd),
                }

            with observe_run_stage(
                langfuse_client,
                run_id=run_id,
                name="estimator_branch",
                as_type="agent",
                trace_name=f"rfp_run:{run_id}",
                user_id=actor,
                metadata={
                    "agent": "estimator",
                    "workflow_stage": "parallel_estimation",
                    "requirements_version": req_ver,
                    "rate_card_version": rate_card.version,
                    "estimation_template_version": template.version,
                },
            ) as branch_obs:
                with session_factory() as exec_s:
                    estimate = run_estimator(
                        exec_s,
                        run_id=run_id,
                        expected_requirements_version=req_ver,
                        actor=actor,
                        router=router,
                        idempotency_key=est_key,
                    )
                    save_estimate_result(exec_s, run_id=run_id, result=estimate)
                    run = exec_s.get(Run, run_id)
                    if run is not None:
                        run.estimation_status = "completed"
                        run.estimation_error = None
                    exec_s.flush()

                if branch_obs is not None:
                    branch_obs.update(
                        metadata={
                            "estimation_status": "completed",
                            "module_count": len(estimate.modules),
                            "total_hours": float(estimate.total_hours),
                            "calculation_duration_ms": estimate.calculation_duration_ms,
                            "rate_card_version": estimate.rate_card_version,
                            "estimation_template_version": estimate.estimation_template_version,
                        }
                    )
                return {
                    "estimation_status": "completed",
                    "estimation_error": None,
                    "estimation_total_cost_usd": str(estimate.total_cost_usd),
                }
        except Exception as exc:
            _LOGGER.warning("Estimator branch failed for run %s (%s).", run_id, type(exc).__name__)
            branch_status, safe_err = _persist_branch_error(
                agent_name="estimator",
                step_name="estimator_pricing",
                idemp_key=est_key,
                exc=exc,
            )
            return {
                "estimation_status": branch_status,
                "estimation_error": safe_err,
                "estimation_total_cost_usd": None,
            }

    def join_node(state: Phase8WorkflowState) -> dict[str, Any]:
        with session_factory() as s:
            run = s.get(Run, run_id)
            if run is None:
                raise SupervisorError(f"Run {run_id} was not found.")
            r_status = state.get("research_status") or run.research_status
            e_status = state.get("estimation_status") or run.estimation_status

            if r_status == "completed" and e_status == "completed":
                parallel_status = "completed"
                run.parallel_execution_status = "completed"
                run.status = "running"
                run.current_step = "phase_8_completed"
                run.error_message = None
            elif "completed" in (r_status, e_status):
                parallel_status = "partial_completed"
                run.parallel_execution_status = "partial_completed"
                run.status = "failed"
                run.current_step = "parallel_retry_required"
                run.error_message = (
                    state.get("research_error")
                    or state.get("estimation_error")
                    or "One parallel branch failed and requires retry."
                )
            else:
                parallel_status = "failed"
                run.parallel_execution_status = "failed"
                run.status = "failed"
                run.current_step = "parallel_retry_required"
                run.error_message = "Both Researcher and Estimator branches failed."
            s.flush()

        with observe_run_stage(
            langfuse_client,
            run_id=run_id,
            name="join_research_and_estimation",
            as_type="span",
            user_id=actor,
            metadata={
                "workflow_stage": "parallel_join",
                "research_status": r_status,
                "estimation_status": e_status,
                "parallel_execution_status": parallel_status,
            },
        ):
            pass

        return {
            "parallel_execution_status": parallel_status,
            "workflow_status": "phase_8_completed"
            if parallel_status == "completed"
            else "parallel_retry_required",
        }

    return approval_gate_node, researcher_node, estimator_node, join_node


def run_phase8_parallel(
    *,
    run_id: UUID,
    router: ProviderRouter,
    retrieval_service: RetrievalService,
    actor: str | None = None,
    session_factory: Callable[[], AbstractContextManager[Session]] = session_scope,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = MAX_RUN_STEPS,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    langfuse_client: Any = None,
) -> Phase8ParallelOutcome:
    """Execute or safely recover Phase 8 concurrent Researcher + Estimator via LangGraph."""
    lf_client = langfuse_client if langfuse_client is not None else get_langfuse_client(settings)

    with session_factory() as s:
        verify_checkpoint_1_approval(s, run_id=run_id, actor=actor)
        run = s.get(Run, run_id)
        if run is None:
            raise SupervisorError(f"Run {run_id} was not found.")
        _, trace_id = _ensure_run_correlation_ids(run)
        thread_id = compute_phase8_parallel_thread_id(run.id)
        req_ver = run.requirements_version or 1
        lang: Literal["en", "fr"] = "fr" if run.language == "fr" else "en"
        s.flush()

    tracker = {"reused_research": False, "reused_estimate": False}
    approval_gate_node, researcher_node, estimator_node, join_node = _build_phase8_nodes(
        run_id=run_id,
        actor=actor,
        session_factory=session_factory,
        router=router,
        retrieval_service=retrieval_service,
        budget_usd=budget_usd,
        max_steps=max_steps,
        langfuse_client=lf_client,
        branch_tracker=tracker,
    )

    with _checkpointer_context(checkpointer, settings) as active_cp:
        graph = build_phase8_parallel_graph(
            approval_gate_node=approval_gate_node,
            researcher_node=researcher_node,
            estimator_node=estimator_node,
            join_node=join_node,
            checkpointer=active_cp,
        )
        config = {"configurable": {"thread_id": thread_id}}
        initial_state: Phase8WorkflowState = {
            "run_id": str(run_id),
            "thread_id": thread_id,
            "language": lang,
            "requirements_version": req_ver,
        }
        with observe_run_stage(
            lf_client,
            run_id=run_id,
            name="phase_8_parallel_workflow",
            as_type="chain",
            trace_name=f"rfp_run:{run_id}",
            user_id=actor,
            metadata={
                "workflow_stage": "phase_8_parallel",
                "requirements_version": req_ver,
            },
        ):
            graph.invoke(initial_state, config)

    flush_langfuse(lf_client)

    with session_factory() as s:
        run = s.get(Run, run_id)
        assert run is not None
        research_res = load_research_result(s, run_id)
        estimate_res = load_estimate_result(s, run_id)
        total_cost = get_run_total_cost(s, run_id)
        return Phase8ParallelOutcome(
            run_id=run_id,
            thread_id=thread_id,
            trace_id=trace_id,
            research_status=run.research_status,
            estimation_status=run.estimation_status,
            parallel_execution_status=run.parallel_execution_status,
            research_result=research_res,
            estimate_result=estimate_res,
            research_error=run.research_error,
            estimation_error=run.estimation_error,
            total_cost_usd=total_cost,
            reused_research=tracker["reused_research"],
            reused_estimate=tracker["reused_estimate"],
        )
