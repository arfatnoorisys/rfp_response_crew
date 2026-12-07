"""Proposal generation service: prerequisite gate, versioning, persistence, and idempotency."""

from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.agents.writer import WRITER_VERSION, run_writer
from src.database.models.draft import Draft
from src.database.models.library_document import LibraryDocument
from src.database.models.run import Run
from src.providers.router import ProviderRouter
from src.schemas.estimate import EstimateResult
from src.schemas.evidence import ResearchResult
from src.schemas.proposal import (
    PROPOSAL_SECTION_KEYS,
    ProposalDraft,
    WriterInput,
    WriterRequirementInput,
)
from src.services.approval_service import load_approved_run_context
from src.services.estimation_service import load_estimate_result
from src.services.retrieval import load_research_result


class ProposalServiceError(RuntimeError):
    """Base error for Proposal Service operations."""


class ProposalPrerequisiteError(ProposalServiceError):
    """Raised when Writer prerequisites (CP1 approval, parallel join, outputs) fail."""


def compute_writer_idempotency_key(
    *,
    run_id: UUID,
    requirements_version: int,
    rate_card_version: int,
    estimation_template_version: int,
    writer_version: str = WRITER_VERSION,
) -> str:
    """Build a stable idempotency key bound to run, approved requirements, and estimate versions."""
    raw = (
        f"{run_id}:v{requirements_version}:rc{rate_card_version}:"
        f"tpl{estimation_template_version}:{writer_version}"
    ).encode()
    digest = sha256(raw).hexdigest()[:20]
    return (
        f"writer:{writer_version}:v{requirements_version}:"
        f"rc{rate_card_version}:tpl{estimation_template_version}:{digest}"
    )


def resolve_writer_step_key(
    session: Session,
    *,
    run_id: UUID,
    idempotency_key: str,
    force_regenerate: bool,
) -> tuple[int, str]:
    """Return `(next_version, step_key)` ensuring forced regenerations use a distinct step key."""
    next_version = get_next_draft_version(session, run_id)
    step_key = f"{idempotency_key}:v{next_version}" if force_regenerate else idempotency_key
    return next_version, step_key


def _validate_estimate_consistency(estimate: EstimateResult, run_id: UUID, req_ver: int) -> None:
    if estimate.run_id != run_id:
        raise ProposalPrerequisiteError(
            f"Estimator output belongs to run {estimate.run_id}, expected {run_id}."
        )
    if estimate.requirements_version != req_ver:
        raise ProposalPrerequisiteError(
            f"Estimator output is stale (v{estimate.requirements_version}), "
            f"expected approved requirements v{req_ver}."
        )
    if estimate.base_cost_usd + estimate.contingency_usd != estimate.total_cost_usd:
        raise ProposalPrerequisiteError(
            "Estimator financial totals are inconsistent "
            "(base_cost_usd + contingency_usd != total_cost_usd)."
        )
    if estimate.modules:
        mod_hours = sum((m.module_hours for m in estimate.modules), Decimal("0"))
        mod_sub = sum((m.module_subtotal_usd for m in estimate.modules), Decimal("0"))
        if mod_hours != estimate.total_hours or mod_sub != estimate.base_cost_usd:
            raise ProposalPrerequisiteError(
                "Estimator module breakdown totals do not match total_hours or base_cost_usd."
            )


def _validate_research_consistency(research: ResearchResult, run_id: UUID, req_ver: int) -> None:
    if research.run_id != run_id:
        raise ProposalPrerequisiteError(
            f"Researcher output belongs to run {research.run_id}, expected {run_id}."
        )
    if research.requirements_version != req_ver:
        raise ProposalPrerequisiteError(
            f"Researcher output is stale (v{research.requirements_version}), "
            f"expected approved requirements v{req_ver}."
        )


def resolve_tender_title(session: Session, run: Run) -> str:
    """Return the authoritative tender title from LibraryDocument or Run fallback."""
    tender_title = run.name or run.tender_filename
    if run.tender_document_id is not None:
        doc = session.get(LibraryDocument, run.tender_document_id)
        if doc is not None and doc.title:
            tender_title = doc.title
    return tender_title


def build_writer_input(
    session: Session,
    *,
    run_id: UUID,
    actor: str | None = None,
    expected_requirements_version: int | None = None,
) -> WriterInput:
    """Enforce all Phase 9 prerequisites and build a controlled WriterInput."""
    run, current_version, requirements = load_approved_run_context(
        session,
        run_id=run_id,
        expected_requirements_version=expected_requirements_version,
        actor=actor,
    )

    if run.language not in ("en", "fr"):
        raise ProposalPrerequisiteError(
            f"Unsupported tender language '{run.language}'. Only 'en' and 'fr' are supported."
        )

    if run.parallel_execution_status in {"failed", "partial_completed"} or (
        run.parallel_execution_status != "completed"
        and (run.research_status != "completed" or run.estimation_status != "completed")
    ):
        raise ProposalPrerequisiteError(
            f"Parallel join has not completed for run {run_id} "
            f"(parallel_execution_status='{run.parallel_execution_status}')."
        )
    if run.research_status != "completed":
        raise ProposalPrerequisiteError(
            f"Researcher has not completed successfully (research_status='{run.research_status}')."
        )
    if run.estimation_status != "completed":
        raise ProposalPrerequisiteError(
            f"Estimator has not completed successfully "
            f"(estimation_status='{run.estimation_status}')."
        )
    if run.parallel_execution_status != "completed":
        run.parallel_execution_status = "completed"

    research = load_research_result(session, run_id)
    if research is None:
        raise ProposalPrerequisiteError(f"Persisted Researcher output is missing for run {run_id}.")
    _validate_research_consistency(research, run_id, current_version)

    estimate = load_estimate_result(session, run_id)
    if estimate is None:
        raise ProposalPrerequisiteError(f"Persisted Estimator output is missing for run {run_id}.")
    _validate_estimate_consistency(estimate, run_id, current_version)

    tender_title = resolve_tender_title(session, run)

    analysis = run.analysis_result if isinstance(run.analysis_result, dict) else {}
    contradictions = [
        f"{c.get('requirement_id_a', '?')} vs {c.get('requirement_id_b', '?')}: "
        f"{c.get('explanation', '')}"
        for c in (analysis.get("contradictions") or [])
        if isinstance(c, dict)
    ]
    suspicious = [
        f"Page {s.get('source_page', '?')}: {s.get('explanation', '')}"
        for s in (analysis.get("suspicious_instructions") or [])
        if isinstance(s, dict)
    ]

    return WriterInput(
        run_id=run.id,
        requirements_version=current_version,
        tender_title=tender_title,
        tender_language="fr" if run.language == "fr" else "en",
        client_name=analysis.get("client_name"),
        submission_context=str(analysis.get("submission_context") or ""),
        deadline=analysis.get("deadline"),
        tender_background=str(analysis.get("summary") or analysis.get("tender_background") or ""),
        evaluation_criteria=[str(x) for x in (analysis.get("evaluation_criteria") or []) if x],
        contradictions=contradictions,
        suspicious_instructions=suspicious,
        approved_requirements=[
            WriterRequirementInput(
                requirement_id=r.requirement_id,
                text=r.text,
                priority=r.priority,
                category=r.category or "",
                source_page=r.source_page,
                status=r.status,
                notes=r.notes or "",
                clarification_required=bool(r.clarification_required),
            )
            for r in requirements
        ],
        research_result=research,
        estimate_result=estimate,
    )


def get_next_draft_version(session: Session, run_id: UUID) -> int:
    """Return the next sequential draft version for a run (1 if none exist)."""
    max_ver = session.scalar(select(func.max(Draft.version)).where(Draft.run_id == run_id))
    return int(max_ver or 0) + 1


def list_draft_versions(session: Session, run_id: UUID) -> list[int]:
    """Return all persisted proposal draft version numbers for a run, newest first."""
    stmt = (
        select(Draft.version)
        .where(Draft.run_id == run_id)
        .distinct()
        .order_by(Draft.version.desc())
    )
    return [int(v) for v in session.scalars(stmt).all()]


def load_proposal_draft(session: Session, run_id: UUID) -> ProposalDraft | None:
    """Load and validate the latest persisted ProposalDraft from `runs.proposal_draft`."""
    run = session.get(Run, run_id)
    if run is None or not run.proposal_draft:
        return None
    return ProposalDraft.model_validate(run.proposal_draft)


def load_draft_sections(
    session: Session,
    run_id: UUID,
    *,
    version: int | None = None,
) -> list[Draft]:
    """Load persisted Draft ORM rows for a run (latest version by default)."""
    target_version = version
    if target_version is None:
        max_ver = session.scalar(select(func.max(Draft.version)).where(Draft.run_id == run_id))
        if max_ver is None:
            return []
        target_version = int(max_ver)

    stmt = (
        select(Draft)
        .where(Draft.run_id == run_id, Draft.version == target_version)
        .order_by(Draft.section_order.asc().nulls_last(), Draft.created_at.asc())
    )
    rows = list(session.scalars(stmt).all())
    order_map: dict[str, int] = {key: idx for idx, key in enumerate(PROPOSAL_SECTION_KEYS)}
    rows.sort(key=lambda r: (r.section_order or 99, order_map.get(r.section, 99)))
    return rows


def save_proposal_draft(
    session: Session,
    *,
    run_id: UUID,
    draft: ProposalDraft,
) -> ProposalDraft:
    """Persist all 9 proposal sections to `drafts` and snapshot to `runs.proposal_draft`."""
    run = session.get(Run, run_id)
    if run is None:
        raise ProposalServiceError(f"Run {run_id} was not found.")

    bound = draft.model_copy(update={"run_id": run_id})

    # Supersede older draft versions only when saving a new validated version
    prior_drafts = list(
        session.scalars(
            select(Draft).where(Draft.run_id == run_id, Draft.version < bound.version)
        ).all()
    )
    for old in prior_drafts:
        if old.status == "draft":
            old.status = "superseded"

    existing_same = {
        d.section: d
        for d in session.scalars(
            select(Draft).where(Draft.run_id == run_id, Draft.version == bound.version)
        ).all()
    }

    for sec in bound.sections:
        row = existing_same.get(sec.section_key)
        if row is None:
            row = Draft(
                run_id=run_id,
                section=sec.section_key,
                version=bound.version,
                content=sec.content,
                language=bound.language,
                status=sec.status,
            )
            session.add(row)
        row.content = sec.content
        row.language = bound.language
        row.status = sec.status
        row.title = sec.title
        row.section_order = sec.section_order
        row.section_metadata = {
            "evidence_references": list(sec.evidence_references),
            "requirement_references": list(sec.requirement_references),
            "claim_references": [c.model_dump(mode="json") for c in sec.claim_references],
            "warnings": list(sec.warnings),
        }

    run.proposal_draft = bound.model_dump(mode="json")
    run.writer_status = "completed"
    run.writer_error = None

    # Invalidate any active Checkpoint 2 approval whenever a new draft version is saved.
    from src.services.proposal_approval_service import invalidate_proposal_approvals

    invalidate_proposal_approvals(
        session,
        run_id=run_id,
        reason=f"Invalidated by new proposal draft v{bound.version}.",
    )
    session.flush()
    return bound


def generate_proposal_draft(
    session: Session,
    *,
    run_id: UUID,
    router: ProviderRouter,
    actor: str | None = None,
    expected_requirements_version: int | None = None,
    force_regenerate: bool = False,
    lock_budget_check: bool = True,
    prevalidated_input: WriterInput | None = None,
) -> tuple[ProposalDraft, bool]:
    """Validate prerequisites, enforce idempotency, run Writer, and persist 9-section draft."""
    writer_input = prevalidated_input or build_writer_input(
        session,
        run_id=run_id,
        actor=actor,
        expected_requirements_version=expected_requirements_version,
    )

    idemp_key = compute_writer_idempotency_key(
        run_id=run_id,
        requirements_version=writer_input.requirements_version,
        rate_card_version=writer_input.estimate_result.rate_card_version,
        estimation_template_version=writer_input.estimate_result.estimation_template_version,
    )

    if not force_regenerate and not writer_input.correction_instructions:
        existing = load_proposal_draft(session, run_id)
        if (
            existing is not None
            and existing.generation_status == "completed"
            and existing.idempotency_key == idemp_key
            and existing.language == writer_input.tender_language
            and existing.requirements_version == writer_input.requirements_version
        ):
            return existing, True

    next_version, step_key = resolve_writer_step_key(
        session,
        run_id=run_id,
        idempotency_key=idemp_key,
        force_regenerate=force_regenerate or bool(writer_input.correction_instructions),
    )
    draft = run_writer(
        writer_input=writer_input,
        router=router,
        run_id=run_id,
        version=next_version,
        idempotency_key=step_key,
        session=session,
        lock_budget_check=lock_budget_check,
    )
    draft = draft.model_copy(update={"idempotency_key": idemp_key})
    persisted = save_proposal_draft(session, run_id=run_id, draft=draft)
    return persisted, False
