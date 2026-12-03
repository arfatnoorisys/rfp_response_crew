"""Minimal deterministic Supervisor for Phase 5 tender extraction and analysis."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.agents.analyst import ANALYST_PROMPT_VERSION, analyze_tender_pages
from src.database.models.library_document import LibraryDocument
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.graph.phase5_graph import Phase5GraphState, build_phase5_graph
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
    return f"Analysis failed ({type(exc).__name__})."


@dataclass(frozen=True, slots=True)
class Phase5RunOutcome:
    """Result returned by the deterministic Supervisor after Phase 5 execution."""

    run_id: UUID
    tender_document_id: UUID
    status: str
    analysis_result: TenderAnalysisResult
    total_cost_usd: Decimal
    reused_persisted_result: bool


def compute_analysis_idempotency_key(
    *,
    tender_document_id: UUID,
    content_hash: str,
    analysis_version: str = ANALYST_PROMPT_VERSION,
) -> str:
    """Build a stable idempotency key for Requirements Analyst execution."""
    raw = f"{tender_document_id}:{content_hash}:{analysis_version}".encode()
    digest = hashlib.sha256(raw).hexdigest()[:24]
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


def run_phase5_analysis(
    session: Session,
    *,
    storage: S3Storage,
    router: ProviderRouter,
    tender_document_id: UUID,
    run_id: UUID | None = None,
    run_name: str | None = None,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int = MAX_RUN_STEPS,
    analysis_version: str = ANALYST_PROMPT_VERSION,
) -> Phase5RunOutcome:
    """Execute or safely resume Phase 5 (PDF extraction + Requirements Analyst + persistence)."""
    tender = _load_valid_tender(session, tender_document_id)
    language_hint: Literal["en", "fr"] = "fr" if tender.language == "fr" else "en"

    if run_id is not None:
        run = session.get(Run, run_id)
        if run is None:
            raise SupervisorError(f"Run {run_id} was not found.")
        if run.tender_document_id is None:
            raise RunOwnershipError(
                f"Run {run_id} has no associated tender document and cannot be resumed."
            )
        if run.tender_document_id != tender_document_id:
            raise RunOwnershipError(f"Run {run_id} belongs to a different tender document.")
    else:
        run = Run(
            name=run_name or f"Analysis: {tender.title}",
            tender_document_id=tender.id,
            status="pending",
            language=language_hint,
            tender_filename=tender.original_filename,
            tender_storage_key=tender.storage_key,
        )
        session.add(run)
        session.flush()

    idempotency_key = compute_analysis_idempotency_key(
        tender_document_id=tender.id,
        content_hash=tender.content_hash,
        analysis_version=analysis_version,
    )

    # Application-level paid-call idempotency: reuse persisted completed analysis if available.
    completed_step = get_completed_step(session, run.id, idempotency_key)
    persisted_result = load_analysis_result(session, run.id)
    if completed_step is not None and persisted_result is not None:
        if run.status in {"pending", "running", "failed"}:
            run.status = "awaiting_approval"
            run.current_step = "checkpoint_1_pending"
            run.error_message = None
            session.flush()
        return Phase5RunOutcome(
            run_id=run.id,
            tender_document_id=tender.id,
            status=run.status,
            analysis_result=persisted_result,
            total_cost_usd=get_run_total_cost(session, run.id),
            reused_persisted_result=True,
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

    def extract_node(state: Phase5GraphState) -> dict[str, Any]:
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
        return {"extraction": extraction}

    def analyze_node(state: Phase5GraphState) -> dict[str, Any]:
        extraction = state["extraction"]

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
        return {"analysis_result": result}

    graph = build_phase5_graph(extract_node=extract_node, analyze_node=analyze_node)

    try:
        final_state = graph.invoke(
            {
                "tender_document_id": str(tender.id),
                "storage_key": tender.storage_key,
                "filename": tender.original_filename,
            }
        )
    except Exception as exc:
        _LOGGER.warning("Phase 5 run %s failed with %s", run.id, type(exc).__name__)
        run.status = "failed"
        run.error_message = _sanitize_run_error(exc)
        run.completed_at = datetime.now(UTC)
        session.flush()
        raise

    analysis_result: TenderAnalysisResult = final_state["analysis_result"]
    run.status = "awaiting_approval"
    run.current_step = "checkpoint_1_pending"
    run.completed_at = None
    run.error_message = None
    session.flush()

    return Phase5RunOutcome(
        run_id=run.id,
        tender_document_id=tender.id,
        status=run.status,
        analysis_result=analysis_result,
        total_cost_usd=get_run_total_cost(session, run.id),
        reused_persisted_result=False,
    )
