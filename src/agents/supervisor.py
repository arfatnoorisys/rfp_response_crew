"""Deterministic Supervisor orchestrating Phase 5/6 via LangGraph and PostgresSaver."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager, nullcontext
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
from src.agents.compliance_reviewer import ComplianceReviewerError
from src.agents.estimator import ESTIMATOR_VERSION, EstimatorError, run_estimator
from src.agents.researcher import RESEARCHER_VERSION, ResearcherError, run_researcher
from src.agents.writer import WriterError
from src.config import Settings
from src.database.checkpoint import open_checkpointer
from src.database.models.library_document import LibraryDocument
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.database.session import session_scope
from src.graph.state import RFPWorkflowState
from src.graph.workflow import build_rfp_workflow_graph, compute_thread_id
from src.observability.langfuse_client import (
    flush_langfuse,
    get_langfuse_client,
    get_run_trace_id,
    get_run_trace_url,
    observe_run_stage,
    record_checkpoint_event,
    redact_string,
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
from src.schemas.compliance import ComplianceReview
from src.schemas.estimate import EstimateResult
from src.schemas.evidence import ResearchResult
from src.schemas.proposal import ProposalDraft
from src.schemas.proposal_approval import ProposalExportRecord
from src.services.approval_service import (
    ApprovalRequiredError,
    authorize_run_actor,
    get_checkpoint_1_approval,
    verify_checkpoint_1_approval,
)
from src.services.compliance_service import (
    ComplianceServiceError,
    load_compliance_review,
    review_latest_proposal_draft,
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
from src.services.proposal_approval_service import (
    ELIGIBLE_REVIEW_STATUSES,
    approve_checkpoint_2,
    get_active_proposal_approval,
    reject_checkpoint_2,
    verify_checkpoint_2_approval,
)
from src.services.proposal_export_service import (
    ProposalExportError,
    export_approved_proposal,
    list_proposal_exports,
)
from src.services.proposal_service import (
    ProposalPrerequisiteError,
    build_writer_input,
    compute_writer_idempotency_key,
    generate_proposal_draft,
    load_proposal_draft,
    resolve_tender_title,
    resolve_writer_step_key,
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
    if isinstance(
        exc,
        (
            ApprovalRequiredError,
            EstimatorConfigError,
            EstimatorValidationError,
            EstimatorError,
            ResearcherError,
            WriterError,
            ProposalPrerequisiteError,
            ComplianceReviewerError,
            ComplianceServiceError,
            ProposalExportError,
        ),
    ):
        return redact_string(str(exc))[:500]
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


@dataclass(frozen=True, slots=True)
class Phase9WriterOutcome:
    """Result returned after Phase 9 Writer execution."""

    run_id: UUID
    thread_id: str
    trace_id: str
    writer_status: str
    writer_error: str | None
    draft: ProposalDraft | None
    total_cost_usd: Decimal
    reused_draft: bool = False


@dataclass(frozen=True, slots=True)
class Phase10ReviewOutcome:
    """Result returned after Phase 10 Compliance Reviewer (and optional correction loop)."""

    run_id: UUID
    thread_id: str
    trace_id: str
    review_status: str
    review_error: str | None
    review: ComplianceReview | None
    draft: ProposalDraft | None
    correction_cycles: int
    total_cost_usd: Decimal
    is_paused_at_checkpoint_2: bool = False


@dataclass(frozen=True, slots=True)
class Checkpoint2ResumeOutcome:
    """Result returned after resuming Checkpoint 2 and optional DOCX export."""

    run_id: UUID
    thread_id: str
    trace_id: str
    decision: Literal["approved", "rejected"]
    status: str
    current_step: str | None
    proposal_version: int
    review_version: int
    export_record: ProposalExportRecord | None = None
    reused_export: bool = False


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
        "thread_id": compute_thread_id(run.id),
        "tender_document_id": str(tender.id),
        "storage_key": tender.storage_key,
        "filename": tender.original_filename,
        "language": language_hint,
        "workflow_stage": "requirements_analyst",
    }


def _ensure_run_correlation_ids(run: Run) -> tuple[str, str]:
    """Ensure a Run has stable, persisted langgraph_thread_id and langfuse_trace_id."""
    if not run.langgraph_thread_id:
        run.langgraph_thread_id = compute_thread_id(run.id)
    if not run.langfuse_trace_id:
        run.langfuse_trace_id = get_run_trace_id(run.id)
    return run.langgraph_thread_id, run.langfuse_trace_id


def _make_detached_run_ref(
    run: Run,
    *,
    thread_id: str,
    trace_id: str,
    language: str | None = None,
    requirements_version: int | None = None,
) -> Run:
    """Create a detached Run reference for graph node closures across sessions."""
    return Run(
        id=run.id,
        tender_document_id=run.tender_document_id,
        created_by=run.created_by,
        status=run.status,
        language=language or run.language,
        tender_filename=run.tender_filename,
        tender_storage_key=run.tender_storage_key,
        requirements_version=(
            requirements_version if requirements_version is not None else run.requirements_version
        ),
        langgraph_thread_id=thread_id,
        langfuse_trace_id=trace_id,
    )


def _build_workflow_for_run(
    session: Session | None,
    *,
    run: Run,
    tender: LibraryDocument | None,
    storage: S3Storage | None,
    router: ProviderRouter | None,
    retrieval_service: RetrievalService | None = None,
    checkpointer: BaseCheckpointSaver[Any],
    idempotency_key: str | None = None,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = MAX_RUN_STEPS,
    analysis_version: str = ANALYST_PROMPT_VERSION,
    langfuse_client: Any = None,
    actor: str | None = None,
    session_factory: Callable[[], AbstractContextManager[Session]] = session_scope,
    run_downstream_after_approval: bool = False,
    run_writer_after_join: bool = False,
    force_regenerate_writer: bool = False,
    run_compliance_after_writer: bool = False,
    force_review: bool = False,
    branch_tracker: dict[str, bool] | None = None,
) -> Any:
    """Build the single unified LangGraph StateGraph bound to this run and checkpointer."""
    language_hint: Literal["en", "fr"] = "fr" if run.language == "fr" else "en"
    tracker = branch_tracker if branch_tracker is not None else {}

    @contextmanager
    def _use_session():
        if session is not None:
            yield session
        else:
            with session_factory() as s:
                yield s

    def _reserve_or_raise(
        active_session: Session, agent_name: str, step_name: str, key: str
    ) -> None:
        try:
            reserve_run_step(
                active_session,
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
        with _use_session() as active_session:
            completed_step = get_completed_step(active_session, run.id, idempotency_key)
            persisted = load_analysis_result(active_session, run.id)
            if completed_step is not None and persisted is not None:
                return {
                    "requirements_version": run.requirements_version or 1,
                    "requirement_count": len(persisted.requirements),
                    "workflow_stage": "checkpoint_1",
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
                _reserve_or_raise(
                    active_session, "supervisor", "extract_pdf", f"{idempotency_key}:extract_pdf"
                )
                extraction: TenderPDFExtraction = load_and_extract_tender_pdf(
                    storage,
                    document_id=state["tender_document_id"],
                    storage_key=state["storage_key"],
                    filename=state["filename"],
                )
                record_step_cost(
                    active_session,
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
                            active_session,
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
                    session=active_session,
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
                    save_analysis_result(active_session, run_id=run.id, result=result)
                    _reserve_or_raise(
                        active_session,
                        "requirements_analyst",
                        "save_compliance_matrix",
                        idempotency_key,
                    )
                    record_step_cost(
                        active_session,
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
                "workflow_stage": "checkpoint_1",
                "workflow_status": "awaiting_approval",
            }

    def verify_resume_node(state: RFPWorkflowState, resume_payload: Any) -> dict[str, Any]:
        if not isinstance(resume_payload, dict):
            raise SupervisorError("Invalid Checkpoint 1 resume payload: expected mapping.")
        decision = resume_payload.get("decision")
        resume_actor = str(resume_payload.get("actor") or actor or "").strip()
        if decision not in {"approved", "rejected"}:
            raise SupervisorError(f"Unsupported Checkpoint 1 decision: '{decision}'.")

        with _use_session() as active_session:
            if decision == "approved":
                approval = verify_checkpoint_1_approval(
                    active_session,
                    run_id=run.id,
                    actor=resume_actor or None,
                )
                req_ver = approval.requirements_version or (run.requirements_version or 1)
                return {
                    "checkpoint_1_decision": "approved",
                    "checkpoint_1_actor": approval.approved_by or resume_actor,
                    "checkpoint_1_requirements_version": req_ver,
                    "approved_requirements_version": req_ver,
                    "workflow_stage": "checkpoint_1_approved",
                    "workflow_status": "checkpoint_1_approved",
                }

            approval = get_checkpoint_1_approval(active_session, run.id)
            if run.status != "rejected" and (approval is None or approval.status != "rejected"):
                raise ApprovalRequiredError(
                    f"Run {run.id} has no persisted rejection record for Checkpoint 1."
                )
            return {
                "checkpoint_1_decision": "rejected",
                "checkpoint_1_actor": (approval.approved_by if approval else resume_actor) or "",
                "checkpoint_1_requirements_version": run.requirements_version or 1,
                "workflow_stage": "checkpoint_1_rejected",
                "workflow_status": "rejected",
            }

    def on_approved_node(state: RFPWorkflowState) -> dict[str, Any]:
        with _use_session() as active_session:
            active_run = active_session.get(Run, run.id) or run
            approval = verify_checkpoint_1_approval(
                active_session,
                run_id=run.id,
                actor=(state.get("checkpoint_1_actor") or actor) or None,
            )
            req_ver = approval.requirements_version or (active_run.requirements_version or 1)
            if run_downstream_after_approval:
                active_run.status = "running"
                active_run.current_step = "parallel_research_and_estimation"
                active_run.parallel_execution_status = "running"
                active_run.error_message = None
                active_run.completed_at = None
                if active_run.started_at is None:
                    active_run.started_at = datetime.now(UTC)
            else:
                active_run.status = "completed"
                active_run.current_step = "checkpoint_1_approved"
                active_run.error_message = None
                active_run.completed_at = datetime.now(UTC)
            active_session.flush()
            # Keep caller's run reference synchronized when using an independent session
            if active_run is not run:
                run.status = active_run.status
                run.current_step = active_run.current_step
                run.parallel_execution_status = active_run.parallel_execution_status
                run.error_message = active_run.error_message
                run.completed_at = active_run.completed_at

        record_checkpoint_event(
            langfuse_client,
            run_id=run.id,
            event_name="workflow_checkpoint_1_completed",
            user_id=state.get("checkpoint_1_actor") or actor,
            metadata={
                "workflow_stage": "checkpoint_1_approved",
                "decision": "approved",
                "requirements_version": req_ver,
            },
        )
        return {
            "approved_requirements_version": req_ver,
            "parallel_execution_status": "running" if run_downstream_after_approval else "pending",
            "workflow_stage": "parallel_execution"
            if run_downstream_after_approval
            else "checkpoint_1_approved",
            "workflow_status": "checkpoint_1_approved",
        }

    def on_rejected_node(state: RFPWorkflowState) -> dict[str, Any]:
        with _use_session() as active_session:
            active_run = active_session.get(Run, run.id) or run
            active_run.status = "rejected"
            active_run.current_step = "checkpoint_1_rejected"
            if active_run.completed_at is None:
                active_run.completed_at = datetime.now(UTC)
            active_session.flush()
            if active_run is not run:
                run.status = active_run.status
                run.current_step = active_run.current_step
                run.completed_at = active_run.completed_at

        record_checkpoint_event(
            langfuse_client,
            run_id=run.id,
            event_name="workflow_stopped_rejected",
            user_id=state.get("checkpoint_1_actor") or actor,
            level="WARNING",
            status_message="Workflow stopped after Checkpoint 1 rejection.",
            metadata={
                "workflow_stage": "checkpoint_1_rejected",
                "decision": "rejected",
                "requirements_version": state.get("checkpoint_1_requirements_version"),
            },
        )
        return {
            "workflow_stage": "checkpoint_1_rejected",
            "workflow_status": "rejected",
        }

    if router is not None and retrieval_service is not None:
        researcher_node, estimator_node, join_node = _build_parallel_nodes(
            run_id=run.id,
            actor=actor,
            session_factory=session_factory,
            router=router,
            retrieval_service=retrieval_service,
            budget_usd=budget_usd,
            max_steps=max_steps,
            langfuse_client=langfuse_client,
            branch_tracker=tracker,
        )
    else:

        def _missing_downstream(state: RFPWorkflowState) -> dict[str, Any]:
            raise SupervisorError(
                "Downstream parallel nodes require ProviderRouter and RetrievalService."
            )

        researcher_node = _missing_downstream
        estimator_node = _missing_downstream
        join_node = _missing_downstream

    if router is not None and run_writer_after_join:
        writer_node = _build_writer_node(
            run_id=run.id,
            actor=actor,
            session_factory=session_factory,
            router=router,
            budget_usd=budget_usd,
            max_steps=max_steps,
            langfuse_client=langfuse_client,
            force_regenerate=force_regenerate_writer,
            branch_tracker=tracker,
        )
    else:

        def _waiting_writer(state: RFPWorkflowState) -> dict[str, Any]:
            return {"writer_status": "waiting", "workflow_stage": "phase_8_completed"}

        writer_node = _waiting_writer

    if not run_downstream_after_approval:
        interrupt_before: list[str] | None = ["researcher", "estimator"]
    elif not run_writer_after_join:
        interrupt_before = ["writer"]
    else:
        interrupt_before = None

    compliance_reviewer_node = None
    verify_cp2_node = None
    on_cp2_approved_node = None
    on_cp2_rejected_node = None
    docx_export_node = None

    if run_compliance_after_writer and router is not None:
        compliance_reviewer_node = _build_compliance_reviewer_node(
            run_id=run.id,
            actor=actor,
            session_factory=session_factory,
            router=router,
            budget_usd=budget_usd,
            max_steps=max_steps,
            langfuse_client=langfuse_client,
            force_review=force_review,
            branch_tracker=tracker,
        )
        verify_cp2_node, on_cp2_approved_node, on_cp2_rejected_node, docx_export_node = (
            _build_checkpoint_2_nodes(
                run_id=run.id,
                actor=actor,
                storage=storage,
                session_factory=session_factory,
                langfuse_client=langfuse_client,
                branch_tracker=tracker,
            )
        )

    return build_rfp_workflow_graph(
        analyze_and_persist_node=analyze_and_persist_node,
        verify_resume_node=verify_resume_node,
        on_approved_node=on_approved_node,
        on_rejected_node=on_rejected_node,
        researcher_node=researcher_node,
        estimator_node=estimator_node,
        join_node=join_node,
        writer_node=writer_node,
        compliance_reviewer_node=compliance_reviewer_node,
        verify_checkpoint_2_resume_node=verify_cp2_node,
        on_checkpoint_2_approved_node=on_cp2_approved_node,
        on_checkpoint_2_rejected_node=on_cp2_rejected_node,
        docx_export_node=docx_export_node,
        checkpointer=checkpointer,
        interrupt_before=interrupt_before,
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
    router: ProviderRouter | None = None,
    retrieval_service: RetrievalService | None = None,
    session_factory: Callable[[], AbstractContextManager[Session]] = session_scope,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = MAX_RUN_STEPS,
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

    run_downstream = decision == "approved" and router is not None and retrieval_service is not None

    if decision == "approved":
        approval = verify_checkpoint_1_approval(session, run_id=run.id, actor=cleaned_actor)
        if (
            not run_downstream
            and run.status == "completed"
            and run.current_step == "checkpoint_1_approved"
        ):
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

    if run_downstream:
        # Release the Run row lock before parallel branches open their own sessions.
        session.flush()
        session.commit()

    with _checkpointer_context(checkpointer, settings) as active_cp:
        graph = _build_workflow_for_run(
            None if run_downstream else session,
            run=run,
            tender=None,
            storage=None,
            router=router,
            retrieval_service=retrieval_service,
            checkpointer=active_cp,
            budget_usd=budget_usd,
            max_steps=max_steps,
            langfuse_client=lf_client,
            actor=cleaned_actor,
            session_factory=session_factory,
            run_downstream_after_approval=run_downstream,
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
            if run_downstream and snapshot and snapshot.next:
                with observe_run_stage(
                    lf_client,
                    run_id=run.id,
                    name="workflow_resume_parallel",
                    as_type="span",
                    user_id=cleaned_actor,
                    metadata={
                        "workflow_stage": "parallel_execution",
                        "thread_id": thread_id,
                        "requirements_version": run.requirements_version or 1,
                    },
                ):
                    graph.invoke(None, config)
            else:
                raise SupervisorError(
                    f"LangGraph thread '{thread_id}' is not paused at Checkpoint 1."
                )
        else:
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


def _build_parallel_nodes(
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
    Callable[[RFPWorkflowState], dict[str, Any]],
    Callable[[RFPWorkflowState], dict[str, Any]],
    Callable[[RFPWorkflowState], dict[str, Any]],
]:
    """Build independent, session-safe LangGraph nodes for parallel Researcher + Estimator."""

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

    def researcher_node(state: RFPWorkflowState) -> dict[str, Any]:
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

    def estimator_node(state: RFPWorkflowState) -> dict[str, Any]:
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

    def join_node(state: RFPWorkflowState) -> dict[str, Any]:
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
            "workflow_stage": "phase_8_completed"
            if parallel_status == "completed"
            else "parallel_retry_required",
            "workflow_status": "phase_8_completed"
            if parallel_status == "completed"
            else "parallel_retry_required",
        }

    return researcher_node, estimator_node, join_node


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
    """Execute or recover concurrent Researcher + Estimator on the unified LangGraph thread."""
    lf_client = langfuse_client if langfuse_client is not None else get_langfuse_client(settings)

    with session_factory() as s:
        approval = verify_checkpoint_1_approval(s, run_id=run_id, actor=actor)
        run = s.get(Run, run_id)
        if run is None:
            raise SupervisorError(f"Run {run_id} was not found.")
        thread_id, trace_id = _ensure_run_correlation_ids(run)
        req_ver = approval.requirements_version or (run.requirements_version or 1)
        lang: Literal["en", "fr"] = "fr" if run.language == "fr" else "en"
        run.status = "running"
        run.current_step = "parallel_research_and_estimation"
        run.parallel_execution_status = "running"
        run.error_message = None
        if run.started_at is None:
            run.started_at = datetime.now(UTC)
        s.flush()
        # Snapshot detached attributes for graph construction
        run_ref = Run(
            id=run.id,
            tender_document_id=run.tender_document_id,
            created_by=run.created_by,
            status=run.status,
            language=lang,
            tender_filename=run.tender_filename,
            tender_storage_key=run.tender_storage_key,
            requirements_version=req_ver,
            langgraph_thread_id=thread_id,
            langfuse_trace_id=trace_id,
        )

    tracker = {"reused_research": False, "reused_estimate": False}

    with _checkpointer_context(checkpointer, settings) as active_cp:
        graph = _build_workflow_for_run(
            None,
            run=run_ref,
            tender=None,
            storage=None,
            router=router,
            retrieval_service=retrieval_service,
            checkpointer=active_cp,
            budget_usd=budget_usd,
            max_steps=max_steps,
            langfuse_client=lf_client,
            actor=actor,
            session_factory=session_factory,
            run_downstream_after_approval=True,
            branch_tracker=tracker,
        )
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = graph.get_state(config)
        has_interrupt = bool(
            snapshot
            and snapshot.tasks
            and any(getattr(t, "interrupts", None) for t in snapshot.tasks)
        )
        next_nodes = tuple(snapshot.next) if snapshot and snapshot.next else ()

        with observe_run_stage(
            lf_client,
            run_id=run_id,
            name="phase_8_parallel_workflow",
            as_type="chain",
            trace_name=f"rfp_run:{run_id}",
            user_id=actor,
            metadata={
                "workflow_stage": "phase_8_parallel",
                "thread_id": thread_id,
                "requirements_version": req_ver,
            },
        ):
            if has_interrupt:
                graph.invoke(
                    Command(
                        resume={
                            "decision": "approved",
                            "actor": actor or "",
                            "requirements_version": req_ver,
                        }
                    ),
                    config,
                )
            elif any(
                n in ("researcher", "estimator", "join_research_and_estimation") for n in next_nodes
            ):
                graph.invoke(None, config)
            else:
                initial_state: RFPWorkflowState = {
                    "run_id": str(run_id),
                    "thread_id": thread_id,
                    "language": lang,
                    "requirements_version": req_ver,
                    "approved_requirements_version": req_ver,
                    "checkpoint_1_decision": "approved",
                    "checkpoint_1_actor": actor or "",
                    "checkpoint_1_requirements_version": req_ver,
                    "parallel_execution_status": "running",
                    "workflow_stage": "parallel_execution",
                }
                graph.update_state(config, initial_state, as_node="checkpoint_1_approved")
                graph.invoke(None, config)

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


def _build_writer_node(
    *,
    run_id: UUID,
    actor: str | None,
    session_factory: Callable[[], AbstractContextManager[Session]],
    router: ProviderRouter,
    budget_usd: Decimal,
    max_steps: int,
    langfuse_client: Any,
    force_regenerate: bool,
    branch_tracker: dict[str, bool],
) -> Callable[[RFPWorkflowState], dict[str, Any]]:
    """Build the session-safe LangGraph node for Phase 9 Writer execution."""

    def writer_node(state: RFPWorkflowState) -> dict[str, Any]:
        req_ver = int(
            state.get("approved_requirements_version") or state.get("requirements_version") or 1
        )
        is_correction = state.get("review_status") == "failed"
        next_cycle = int(state.get("correction_cycle") or 0) + 1 if is_correction else 0
        effective_force = force_regenerate or is_correction
        writer_key = f"writer:v{req_ver}:unresolved"
        try:
            with session_factory() as prep_s:
                w_input = build_writer_input(
                    prep_s,
                    run_id=run_id,
                    actor=actor,
                    expected_requirements_version=req_ver,
                )
                if is_correction:
                    prev_review = load_compliance_review(prep_s, run_id)
                    prev_draft = load_proposal_draft(prep_s, run_id)
                    if prev_review is not None and prev_review.correction_requests:
                        w_input = w_input.model_copy(
                            update={
                                "correction_cycle": next_cycle,
                                "correction_instructions": [
                                    c.model_dump(mode="json")
                                    for c in prev_review.correction_requests
                                ],
                                "previous_sections": (
                                    {s.section_key: s.content for s in prev_draft.sections}
                                    if prev_draft is not None
                                    else {}
                                ),
                            }
                        )
                base_key = compute_writer_idempotency_key(
                    run_id=run_id,
                    requirements_version=w_input.requirements_version,
                    rate_card_version=w_input.estimate_result.rate_card_version,
                    estimation_template_version=w_input.estimate_result.estimation_template_version,
                )
                _, writer_key = resolve_writer_step_key(
                    prep_s,
                    run_id=run_id,
                    idempotency_key=base_key,
                    force_regenerate=effective_force,
                )
                if not effective_force:
                    existing_draft = load_proposal_draft(prep_s, run_id)
                    completed_step = get_completed_step(prep_s, run_id, writer_key)
                    if (
                        completed_step is not None
                        and existing_draft is not None
                        and existing_draft.generation_status == "completed"
                        and existing_draft.idempotency_key == base_key
                    ):
                        branch_tracker["reused_draft"] = True
                        run = prep_s.get(Run, run_id)
                        if run is not None:
                            run.writer_status = "completed"
                            run.writer_error = None
                            run.current_step = "phase_9_completed"
                            prep_s.flush()
                        return {
                            "writer_status": "completed",
                            "writer_error": None,
                            "draft_version": existing_draft.version,
                            "draft_section_count": len(existing_draft.sections),
                            "correction_cycle": next_cycle,
                            "workflow_stage": "phase_9_completed",
                            "workflow_status": "phase_9_completed",
                        }

                run = prep_s.get(Run, run_id)
                if run is None:
                    raise SupervisorError(f"Run {run_id} was not found.")
                run.writer_status = "running"
                run.writer_error = None
                run.current_step = "writer"
                check_run_budget(prep_s, run_id, budget_usd=budget_usd, lock_row=True)
                try:
                    reserve_run_step(
                        prep_s,
                        run_id=run_id,
                        agent_name="writer",
                        step_name="writer_generate_proposal",
                        idempotency_key=writer_key,
                        max_steps=max_steps,
                    )
                except ValueError as exc:
                    raise MaxStepsExceededError(str(exc)) from exc
                prep_s.flush()

            with observe_run_stage(
                langfuse_client,
                run_id=run_id,
                name="writer_node",
                as_type="agent",
                trace_name=f"rfp_run:{run_id}",
                user_id=actor,
                metadata={
                    "agent": "writer",
                    "workflow_stage": "proposal_writing",
                    "requirements_version": req_ver,
                    "tender_language": w_input.tender_language,
                },
            ) as writer_obs:
                with session_factory() as exec_s:
                    draft, reused = generate_proposal_draft(
                        exec_s,
                        run_id=run_id,
                        router=router,
                        actor=actor,
                        expected_requirements_version=req_ver,
                        force_regenerate=effective_force,
                        lock_budget_check=False,
                        prevalidated_input=w_input,
                    )
                    if reused:
                        branch_tracker["reused_draft"] = True
                    if get_completed_step(exec_s, run_id, writer_key) is None:
                        record_step_cost(
                            exec_s,
                            run_id=run_id,
                            agent_name="writer",
                            step_name="writer_generate_proposal",
                            idempotency_key=writer_key,
                            status="completed",
                            cost_usd=Decimal("0"),
                            output_data={
                                "draft_version": draft.version,
                                "section_count": len(draft.sections),
                            },
                        )
                    run = exec_s.get(Run, run_id)
                    if run is not None:
                        run.writer_status = "completed"
                        run.writer_error = None
                        run.current_step = "phase_9_completed"
                        run.status = "running"
                    exec_s.flush()

                if writer_obs is not None:
                    writer_obs.update(
                        metadata={
                            "writer_status": "completed",
                            "draft_version": draft.version,
                            "tender_language": draft.language,
                            "section_count": len(draft.sections),
                            "missing_information_count": len(draft.missing_information),
                            "unsupported_claims_count": len(draft.unsupported_claims),
                            "validation_status": draft.generation_status,
                            "generation_duration_ms": draft.generation_duration_ms,
                            "reused_draft": reused,
                        }
                    )
                return {
                    "writer_status": "completed",
                    "writer_error": None,
                    "draft_version": draft.version,
                    "draft_section_count": len(draft.sections),
                    "correction_cycle": next_cycle,
                    "workflow_stage": "phase_9_completed",
                    "workflow_status": "phase_9_completed",
                }
        except Exception as exc:
            _LOGGER.warning("Writer node failed for run %s (%s).", run_id, type(exc).__name__)
            safe_err = _sanitize_run_error(exc)
            w_status = (
                "retry_required" if isinstance(exc, ProviderError) and exc.retryable else "failed"
            )
            try:
                with session_factory() as err_s:
                    if get_completed_step(err_s, run_id, writer_key) is None:
                        record_step_cost(
                            err_s,
                            run_id=run_id,
                            agent_name="writer",
                            step_name="writer_generate_proposal",
                            idempotency_key=writer_key,
                            status="failed",
                            cost_usd=Decimal("0"),
                            error_message=safe_err,
                        )
                    run = err_s.get(Run, run_id)
                    if run is not None:
                        run.writer_status = w_status
                        run.writer_error = safe_err
                        run.current_step = (
                            "writer_retry_required"
                            if w_status == "retry_required"
                            else "writer_failed"
                        )
                        run.error_message = safe_err
                        err_s.flush()
            except Exception:
                _LOGGER.exception("Failed persisting Writer error state for run %s", run_id)
            record_checkpoint_event(
                langfuse_client,
                run_id=run_id,
                event_name="writer_node_failed",
                user_id=actor,
                level="ERROR",
                status_message=type(exc).__name__,
                metadata={"agent": "writer", "writer_status": w_status},
            )
            return {
                "writer_status": w_status,
                "writer_error": safe_err,
                "workflow_stage": "writer_failed",
                "workflow_status": "writer_failed",
            }

    return writer_node


def run_phase9_writer(
    *,
    run_id: UUID,
    router: ProviderRouter,
    retrieval_service: RetrievalService | None = None,
    actor: str | None = None,
    session_factory: Callable[[], AbstractContextManager[Session]] = session_scope,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = MAX_RUN_STEPS,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    langfuse_client: Any = None,
    force_regenerate: bool = False,
) -> Phase9WriterOutcome:
    """Execute or recover Phase 9 Writer on the unified LangGraph thread after parallel join."""
    lf_client = langfuse_client if langfuse_client is not None else get_langfuse_client(settings)

    with session_factory() as s:
        w_input = build_writer_input(s, run_id=run_id, actor=actor)
        run = s.get(Run, run_id)
        if run is None:
            raise SupervisorError(f"Run {run_id} was not found.")
        thread_id, trace_id = _ensure_run_correlation_ids(run)
        req_ver = w_input.requirements_version
        lang = w_input.tender_language
        run_ref = Run(
            id=run.id,
            tender_document_id=run.tender_document_id,
            created_by=run.created_by,
            status=run.status,
            language=lang,
            tender_filename=run.tender_filename,
            tender_storage_key=run.tender_storage_key,
            requirements_version=req_ver,
            langgraph_thread_id=thread_id,
            langfuse_trace_id=trace_id,
        )

    tracker = {"reused_draft": False}

    with _checkpointer_context(checkpointer, settings) as active_cp:
        graph = _build_workflow_for_run(
            None,
            run=run_ref,
            tender=None,
            storage=None,
            router=router,
            retrieval_service=retrieval_service,
            checkpointer=active_cp,
            budget_usd=budget_usd,
            max_steps=max_steps,
            langfuse_client=lf_client,
            actor=actor,
            session_factory=session_factory,
            run_downstream_after_approval=True,
            run_writer_after_join=True,
            force_regenerate_writer=force_regenerate,
            branch_tracker=tracker,
        )
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = graph.get_state(config)
        next_nodes = tuple(snapshot.next) if snapshot and snapshot.next else ()

        with observe_run_stage(
            lf_client,
            run_id=run_id,
            name="phase_9_writer_workflow",
            as_type="chain",
            trace_name=f"rfp_run:{run_id}",
            user_id=actor,
            metadata={
                "workflow_stage": "phase_9_writer",
                "thread_id": thread_id,
                "requirements_version": req_ver,
                "tender_language": lang,
            },
        ):
            if "writer" in next_nodes:
                graph.invoke(None, config)
            else:
                writer_state: RFPWorkflowState = {
                    "run_id": str(run_id),
                    "thread_id": thread_id,
                    "language": lang,
                    "requirements_version": req_ver,
                    "approved_requirements_version": req_ver,
                    "checkpoint_1_decision": "approved",
                    "checkpoint_1_actor": actor or "",
                    "checkpoint_1_requirements_version": req_ver,
                    "research_status": "completed",
                    "estimation_status": "completed",
                    "parallel_execution_status": "completed",
                    "workflow_stage": "writer",
                }
                graph.update_state(config, writer_state, as_node="join_research_and_estimation")
                graph.invoke(None, config)

    flush_langfuse(lf_client)

    with session_factory() as s:
        run = s.get(Run, run_id)
        assert run is not None
        draft = load_proposal_draft(s, run_id)
        total_cost = get_run_total_cost(s, run_id)
    return Phase9WriterOutcome(
        run_id=run_id,
        thread_id=thread_id,
        trace_id=trace_id,
        writer_status=run.writer_status,
        writer_error=run.writer_error,
        draft=draft,
        total_cost_usd=total_cost,
        reused_draft=tracker["reused_draft"],
    )


def _build_compliance_reviewer_node(
    *,
    run_id: UUID,
    actor: str | None,
    session_factory: Callable[[], AbstractContextManager[Session]],
    router: ProviderRouter,
    budget_usd: Decimal,
    max_steps: int,
    langfuse_client: Any,
    force_review: bool,
    branch_tracker: dict[str, bool],
) -> Callable[[RFPWorkflowState], dict[str, Any]]:
    """Build the session-safe LangGraph node for Phase 10 Compliance Reviewer."""

    def compliance_reviewer_node(state: RFPWorkflowState) -> dict[str, Any]:
        cycle = int(state.get("correction_cycle") or 0)
        review_key = f"compliance_reviewer:c{cycle}:unresolved"
        try:
            with session_factory() as prep_s:
                draft = load_proposal_draft(prep_s, run_id)
                if draft is None:
                    raise ComplianceServiceError(f"No proposal draft found for run {run_id}.")
                req_ver = draft.requirements_version
                review_key = f"compliance_reviewer:p{draft.version}:req{req_ver}:c{cycle}"
                run = prep_s.get(Run, run_id)
                if run is None:
                    raise SupervisorError(f"Run {run_id} was not found.")
                run.review_status = "running"
                run.review_error = None
                run.current_step = "compliance_reviewer"
                check_run_budget(prep_s, run_id, budget_usd=budget_usd, lock_row=True)
                try:
                    reserve_run_step(
                        prep_s,
                        run_id=run_id,
                        agent_name="compliance_reviewer",
                        step_name="compliance_reviewer_audit",
                        idempotency_key=review_key,
                        max_steps=max_steps,
                    )
                except ValueError as exc:
                    raise MaxStepsExceededError(str(exc)) from exc
                prep_s.flush()

            with observe_run_stage(
                langfuse_client,
                run_id=run_id,
                name="compliance_reviewer_node",
                as_type="agent",
                trace_name=f"rfp_run:{run_id}",
                user_id=actor,
                metadata={
                    "agent": "compliance_reviewer",
                    "workflow_stage": "compliance_review",
                    "correction_cycle": cycle,
                },
            ) as rev_obs:
                with session_factory() as exec_s:
                    review, reused = review_latest_proposal_draft(
                        exec_s,
                        run_id=run_id,
                        router=router,
                        actor=actor,
                        correction_cycle=cycle,
                        force_review=force_review,
                        lock_budget_check=False,
                    )
                    if reused:
                        branch_tracker["reused_review"] = True
                    if get_completed_step(exec_s, run_id, review_key) is None:
                        record_step_cost(
                            exec_s,
                            run_id=run_id,
                            agent_name="compliance_reviewer",
                            step_name="compliance_reviewer_audit",
                            idempotency_key=review_key,
                            status="completed",
                            cost_usd=Decimal("0"),
                            output_data={
                                "review_version": review.review_version,
                                "overall_status": review.overall_status,
                                "correction_cycle": cycle,
                            },
                        )
                    run = exec_s.get(Run, run_id)
                    if run is not None:
                        if review.overall_status in ELIGIBLE_REVIEW_STATUSES:
                            run.status = "awaiting_approval"
                            run.current_step = "checkpoint_2_pending"
                        else:
                            run.current_step = "writer_correction_required"
                    exec_s.flush()

                if rev_obs is not None:
                    rev_obs.update(
                        metadata={
                            "review_status": review.overall_status,
                            "review_version": review.review_version,
                            "proposal_version": review.proposal_version,
                            "correction_cycle": cycle,
                            "critical_gaps_count": len(review.critical_gaps),
                            "warnings_count": len(review.warnings),
                            "correction_requests_count": len(review.correction_requests),
                        }
                    )
                return {
                    "review_status": review.overall_status,
                    "review_error": None,
                    "review_version": review.review_version,
                    "correction_cycle": cycle,
                    "draft_version": review.proposal_version,
                    "workflow_stage": (
                        "checkpoint_2" if review.overall_status != "failed" else "writer_correction"
                    ),
                }
        except Exception as exc:
            _LOGGER.warning(
                "Compliance Reviewer node failed for run %s (%s).", run_id, type(exc).__name__
            )
            safe_err = _sanitize_run_error(exc)
            r_status = (
                "retry_required" if isinstance(exc, ProviderError) and exc.retryable else "failed"
            )
            try:
                with session_factory() as err_s:
                    if get_completed_step(err_s, run_id, review_key) is None:
                        record_step_cost(
                            err_s,
                            run_id=run_id,
                            agent_name="compliance_reviewer",
                            step_name="compliance_reviewer_audit",
                            idempotency_key=review_key,
                            status="failed",
                            cost_usd=Decimal("0"),
                            error_message=safe_err,
                        )
                    run = err_s.get(Run, run_id)
                    if run is not None:
                        run.review_status = r_status
                        run.review_error = safe_err
                        run.current_step = "review_failed"
                        run.error_message = safe_err
                        err_s.flush()
            except Exception:
                _LOGGER.exception("Failed persisting Compliance Reviewer error for run %s", run_id)
            return {
                "review_status": "error",
                "review_error": safe_err,
                "workflow_stage": "review_failed",
            }

    return compliance_reviewer_node


def _build_checkpoint_2_nodes(
    *,
    run_id: UUID,
    actor: str | None,
    storage: S3Storage | None,
    session_factory: Callable[[], AbstractContextManager[Session]],
    langfuse_client: Any,
    branch_tracker: dict[str, bool],
):
    """Build Checkpoint 2 verify/approve/reject and deterministic DOCX export nodes."""

    def verify_cp2_resume_node(state: RFPWorkflowState, resume_payload: Any) -> dict[str, Any]:
        if not isinstance(resume_payload, dict):
            raise SupervisorError("Checkpoint 2 resume payload must be a dictionary.")
        decision = resume_payload.get("decision")
        resumed_actor = str(resume_payload.get("actor") or actor or "").strip()
        if decision not in {"approved", "rejected"}:
            raise SupervisorError(f"Unsupported Checkpoint 2 decision '{decision}'.")
        with session_factory() as s:
            run = s.get(Run, run_id)
            if run is None:
                raise SupervisorError(f"Run {run_id} was not found.")
            authorize_run_actor(run, actor=resumed_actor, require_actor=True)
            if decision == "approved":
                approval = verify_checkpoint_2_approval(s, run_id=run_id, actor=resumed_actor)
                return {
                    "checkpoint_2_decision": "approved",
                    "checkpoint_2_actor": approval.actor,
                    "checkpoint_2_proposal_version": approval.proposal_version,
                    "checkpoint_2_review_version": approval.review_version,
                    "workflow_stage": "checkpoint_2_approved",
                }
            return {
                "checkpoint_2_decision": "rejected",
                "checkpoint_2_actor": resumed_actor,
                "workflow_stage": "checkpoint_2_rejected",
            }

    def on_cp2_approved_node(state: RFPWorkflowState) -> dict[str, Any]:
        with session_factory() as s:
            verify_checkpoint_2_approval(
                s, run_id=run_id, actor=state.get("checkpoint_2_actor") or actor
            )
            run = s.get(Run, run_id)
            if run is not None:
                run.status = "running"
                run.current_step = "checkpoint_2_approved"
                s.flush()
        return {"workflow_stage": "checkpoint_2_approved", "workflow_status": "running"}

    def on_cp2_rejected_node(state: RFPWorkflowState) -> dict[str, Any]:
        with session_factory() as s:
            run = s.get(Run, run_id)
            if run is not None:
                run.status = "rejected"
                run.current_step = "checkpoint_2_rejected"
                run.completed_at = run.completed_at or datetime.now(UTC)
                s.flush()
        return {
            "export_status": "blocked",
            "workflow_stage": "checkpoint_2_rejected",
            "workflow_status": "rejected",
        }

    def docx_export_node(state: RFPWorkflowState) -> dict[str, Any]:
        if storage is None:
            raise SupervisorError("DOCX export requires configured S3Storage.")
        with session_factory() as s:
            export_rec, reused = export_approved_proposal(
                s,
                run_id=run_id,
                storage=storage,
                actor=state.get("checkpoint_2_actor") or actor,
                langfuse_client=langfuse_client,
            )
            if reused:
                branch_tracker["reused_export"] = True
            return {
                "export_status": "completed",
                "export_id": str(export_rec.export_id),
                "workflow_stage": "proposal_exported",
                "workflow_status": "completed",
            }

    return verify_cp2_resume_node, on_cp2_approved_node, on_cp2_rejected_node, docx_export_node


def run_phase10_compliance_review(
    *,
    run_id: UUID,
    router: ProviderRouter,
    retrieval_service: RetrievalService | None = None,
    actor: str | None = None,
    session_factory: Callable[[], AbstractContextManager[Session]] = session_scope,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = MAX_RUN_STEPS,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    langfuse_client: Any = None,
    force_review: bool = False,
) -> Phase10ReviewOutcome:
    """Execute Phase 10 Compliance Reviewer + bounded correction loop up to Checkpoint 2."""
    lf_client = langfuse_client if langfuse_client is not None else get_langfuse_client(settings)

    with session_factory() as s:
        run = s.get(Run, run_id)
        if run is None:
            raise SupervisorError(f"Run {run_id} was not found.")
        draft = load_proposal_draft(s, run_id)
        if draft is None:
            raise ComplianceServiceError(
                f"Cannot run Compliance Reviewer before Writer draft exists for run {run_id}."
            )
        thread_id, trace_id = _ensure_run_correlation_ids(run)
        run_ref = _make_detached_run_ref(run, thread_id=thread_id, trace_id=trace_id)

    tracker: dict[str, bool] = {"reused_review": False}
    with _checkpointer_context(checkpointer, settings) as active_cp:
        graph = _build_workflow_for_run(
            None,
            run=run_ref,
            tender=None,
            storage=None,
            router=router,
            retrieval_service=retrieval_service,
            checkpointer=active_cp,
            budget_usd=budget_usd,
            max_steps=max_steps,
            langfuse_client=lf_client,
            actor=actor,
            session_factory=session_factory,
            run_downstream_after_approval=True,
            run_writer_after_join=True,
            run_compliance_after_writer=True,
            force_review=force_review,
            branch_tracker=tracker,
        )
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = graph.get_state(config)
        next_nodes = tuple(snapshot.next) if snapshot and snapshot.next else ()

        if "compliance_reviewer" in next_nodes:
            graph.invoke(None, config)
        elif "human_checkpoint_2" not in next_nodes:
            review_seed: RFPWorkflowState = {
                "run_id": str(run_id),
                "thread_id": thread_id,
                "language": run_ref.language,
                "requirements_version": run_ref.requirements_version or 1,
                "approved_requirements_version": run_ref.requirements_version or 1,
                "checkpoint_1_decision": "approved",
                "parallel_execution_status": "completed",
                "writer_status": "completed",
                "draft_version": draft.version,
                "draft_section_count": len(draft.sections),
                "correction_cycle": 0,
                "workflow_stage": "compliance_reviewer",
            }
            graph.update_state(config, review_seed, as_node="writer")
            graph.invoke(None, config)

        post_snap = graph.get_state(config)
        post_next = tuple(post_snap.next) if post_snap and post_snap.next else ()
        paused_cp2 = "human_checkpoint_2" in post_next

    flush_langfuse(lf_client)

    with session_factory() as s:
        run = s.get(Run, run_id)
        if run is None:
            raise SupervisorError(f"Run {run_id} was not found.")
        review = load_compliance_review(s, run_id)
        latest_draft = load_proposal_draft(s, run_id)
        total_cost = get_run_total_cost(s, run_id)

    return Phase10ReviewOutcome(
        run_id=run_id,
        thread_id=thread_id,
        trace_id=trace_id,
        review_status=run.review_status,
        review_error=run.review_error,
        review=review,
        draft=latest_draft,
        correction_cycles=run.review_cycles,
        total_cost_usd=total_cost,
        is_paused_at_checkpoint_2=paused_cp2,
    )


def resume_checkpoint_2(
    *,
    run_id: UUID,
    decision: Literal["approved", "rejected"],
    actor: str,
    comments: str | None = None,
    reason: str | None = None,
    expected_proposal_version: int | None = None,
    expected_review_version: int | None = None,
    storage: S3Storage,
    router: ProviderRouter | None = None,
    retrieval_service: RetrievalService | None = None,
    session_factory: Callable[[], AbstractContextManager[Session]] = session_scope,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    langfuse_client: Any = None,
) -> Checkpoint2ResumeOutcome:
    """Authenticate actor, persist Checkpoint 2 decision, resume LangGraph, and export DOCX."""
    lf_client = langfuse_client if langfuse_client is not None else get_langfuse_client(settings)

    with session_factory() as s:
        run = s.get(Run, run_id)
        if run is None:
            raise SupervisorError(f"Run {run_id} was not found.")
        authorize_run_actor(run, actor=actor, require_actor=True)
        thread_id, trace_id = _ensure_run_correlation_ids(run)

        if decision == "approved":
            approval = approve_checkpoint_2(
                s,
                run_id=run_id,
                actor=actor,
                comments=comments,
                expected_proposal_version=expected_proposal_version,
                expected_review_version=expected_review_version,
                langfuse_client=lf_client,
            )
            p_ver = approval.proposal_version
            r_ver = approval.review_version
        else:
            rejection = reject_checkpoint_2(
                s,
                run_id=run_id,
                actor=actor,
                reason=reason or comments or "",
                langfuse_client=lf_client,
            )
            p_ver = rejection.proposal_version
            r_ver = rejection.review_version

        run_ref = _make_detached_run_ref(run, thread_id=thread_id, trace_id=trace_id)

    tracker: dict[str, bool] = {"reused_export": False}
    with _checkpointer_context(checkpointer, settings) as active_cp:
        graph = _build_workflow_for_run(
            None,
            run=run_ref,
            tender=None,
            storage=storage,
            router=router,
            retrieval_service=retrieval_service,
            checkpointer=active_cp,
            langfuse_client=lf_client,
            actor=actor,
            session_factory=session_factory,
            run_downstream_after_approval=True,
            run_writer_after_join=True,
            run_compliance_after_writer=True,
            branch_tracker=tracker,
        )
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = graph.get_state(config)
        next_nodes = tuple(snapshot.next) if snapshot and snapshot.next else ()

        if "human_checkpoint_2" in next_nodes:
            graph.invoke(Command(resume={"decision": decision, "actor": actor}), config)
        elif decision == "approved":
            # Ensure export still runs via graph if thread was pre-seeded
            with session_factory() as s:
                exports = list_proposal_exports(s, run_id)
                has_done = any(
                    e.proposal_version == p_ver
                    and e.review_version == r_ver
                    and e.export_status == "completed"
                    for e in exports
                )
            if not has_done:
                with session_factory() as s:
                    _, tracker["reused_export"] = export_approved_proposal(
                        s,
                        run_id=run_id,
                        storage=storage,
                        actor=actor,
                        langfuse_client=lf_client,
                    )

    flush_langfuse(lf_client)

    with session_factory() as s:
        run = s.get(Run, run_id)
        if run is None:
            raise SupervisorError(f"Run {run_id} was not found.")
        exports = list_proposal_exports(s, run_id)
        latest_export = exports[0] if exports else None

    return Checkpoint2ResumeOutcome(
        run_id=run_id,
        thread_id=thread_id,
        trace_id=trace_id,
        decision=decision,
        status=run.status,
        current_step=run.current_step,
        proposal_version=p_ver,
        review_version=r_ver,
        export_record=latest_export if decision == "approved" else None,
        reused_export=tracker["reused_export"],
    )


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
    run: Run,
    thread_id: str,
    settings: Settings | None,
    checkpointer: BaseCheckpointSaver[Any] | None,
) -> tuple[tuple[str, ...], bool]:
    """Read actual LangGraph StateSnapshot (next nodes and interrupt flag) safely."""
    try:
        with _checkpointer_context(checkpointer, settings) as active_cp:
            graph = _build_workflow_for_run(
                None,
                run=run,
                tender=None,
                storage=None,
                router=None,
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


def get_workflow_snapshot(
    session: Session,
    *,
    run_id: UUID,
    actor: str | None = None,
    settings: Settings | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = MAX_RUN_STEPS,
) -> WorkflowSnapshot:
    """Return authoritative workflow state from LangGraph checkpointer and PostgreSQL records."""
    run = session.get(Run, run_id)
    if run is None:
        raise SupervisorError(f"Run {run_id} was not found.")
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
        run=run,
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

    # 1. Requirements Analyst node
    a_start, a_end, a_dur, a_retry, a_cost = _summarize_steps(
        steps, ("supervisor", "requirements_analyst")
    )
    has_analysis = run.analysis_result is not None
    if has_analysis:
        analyst_status: NodeStatus = "completed"
        req_count = len((run.analysis_result or {}).get("requirements", []))
        analyst_summary = f"Extracted {req_count} requirements (v{run.requirements_version or 1})."
    elif run.status == "failed" and run.current_step in {None, "requirements_analyst"}:
        analyst_status = "failed"
        analyst_summary = None
    elif run.status == "running" and run.current_step == "requirements_analyst":
        analyst_status = "running"
        analyst_summary = "Extracting pages and classifying requirements."
    else:
        analyst_status = "waiting"
        analyst_summary = None

    # 2. Checkpoint 1 node
    approval_status = approval.status if approval is not None else None
    if run.status == "rejected" or approval_status == "rejected":
        cp1_status: NodeStatus = "failed"
        cp1_summary = "Rejected at Checkpoint 1."
        cp1_error = (approval.rejection_reason if approval else None) or "Matrix rejected."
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

    # 3. Researcher node (only completed when persisted result exists)
    r_start, r_end, r_dur, r_retry, r_cost = _summarize_steps(steps, ("researcher",))
    r_raw = run.research_status or "pending"
    has_research = run.research_result is not None
    if r_raw == "completed" and has_research:
        r_status: NodeStatus = "completed"
        ev_count = len((run.research_result or {}).get("evidence_items", []))
        r_summary = f"Retrieved {ev_count} verified evidence item(s)."
    elif r_raw in {"running", "failed", "retry_required"}:
        r_status = r_raw  # type: ignore[assignment]
        r_summary = None
    else:
        r_status = "waiting"
        r_summary = None

    # 4. Estimator node (only completed when persisted result exists)
    e_start, e_end, e_dur, e_retry, e_cost = _summarize_steps(steps, ("estimator",))
    e_raw = run.estimation_status or "pending"
    has_estimate = run.estimate_result is not None if hasattr(run, "estimate_result") else False
    has_estimate_json = run.estimation_result is not None
    if e_raw == "completed" and (has_estimate_json or has_estimate):
        e_status: NodeStatus = "completed"
        mod_count = len((run.estimation_result or {}).get("modules", []))
        e_summary = f"Calculated {mod_count} module(s) deterministically."
    elif e_raw in {"running", "failed", "retry_required"}:
        e_status = e_raw  # type: ignore[assignment]
        e_summary = None
    else:
        e_status = "waiting"
        e_summary = None

    # 5. Parallel Join node
    p_raw = run.parallel_execution_status or "pending"
    if r_status == "completed" and e_status == "completed" and p_raw == "completed":
        join_status: NodeStatus = "completed"
        join_summary = "Both parallel branches completed and joined."
        join_error = None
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

    # 6. Writer node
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
