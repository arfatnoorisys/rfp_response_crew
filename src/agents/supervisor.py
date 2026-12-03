"""Deterministic Supervisor orchestrating Phase 5/6 via LangGraph and PostgresSaver."""

from __future__ import annotations

import logging
from contextlib import nullcontext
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
from src.config import Settings
from src.database.checkpoint import open_checkpointer
from src.database.models.library_document import LibraryDocument
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.graph.phase6_graph import RFPWorkflowState, build_phase6_graph, compute_thread_id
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
from src.services.approval_service import (
    ApprovalRequiredError,
    authorize_run_actor,
    get_checkpoint_1_approval,
    verify_checkpoint_1_approval,
)
from src.services.pdf_service import (
    PDFExtractionError,
    TenderPDFExtraction,
    load_and_extract_tender_pdf,
)
from src.services.requirement_service import load_analysis_result, save_analysis_result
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
