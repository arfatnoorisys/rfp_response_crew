"""Strictly isolated post-analysis benchmark evaluation service (never exposed to Analyst)."""

from __future__ import annotations

import io
import re
from collections.abc import Mapping
from difflib import SequenceMatcher
from typing import Any
from uuid import UUID

import openpyxl
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config import Settings
from src.database.models.library_document import LibraryDocument
from src.schemas.analysis_result import TenderAnalysisResult
from src.schemas.requirement import Requirement, RequirementPriority
from src.services.auth_service import BENCHMARK_ROLES, require_role
from src.services.file_validation import validate_zip_archive
from src.storage.s3 import S3Storage

_TOKEN_RE = re.compile(r"[a-z0-9àâäéèêëïîôöùûüç]+")


class GoldRequirement(BaseModel):
    """A single gold-standard requirement parsed from an answer-key workbook."""

    requirement_id: str
    priority: str
    source_page: int | None = None
    text: str


class AmbiguousMatch(BaseModel):
    """Candidate match requiring manual review rather than automatic TP credit."""

    gold_id: str
    analyst_id: str
    similarity: float
    gold_page: int | None = None
    analyst_page: int


class TenderBenchmarkReport(BaseModel):
    """Evaluation metrics comparing an Analyst result against a tender's answer key."""

    tender_document_id: UUID
    tender_title: str
    answer_key_id: UUID | None = None
    is_provisional: bool = False
    gold_must_count: int = 0
    analyst_must_count: int = 0
    analyst_total_count: int = 0
    true_positives: int = 0
    false_negatives: int = 0
    false_positives: int = 0
    must_recall: float = 0.0
    precision: float = 0.0
    false_requirement_rate: float = 0.0
    source_page_accuracy: float = 0.0
    duplicate_count: int = 0
    annex_coverage: float = 0.0
    unmatched_gold_ids: list[str] = Field(default_factory=list)
    ambiguous_matches: list[AmbiguousMatch] = Field(default_factory=list)


class AggregateBenchmarkSummary(BaseModel):
    """Aggregate metrics across multiple evaluated tenders."""

    tender_count: int
    total_gold_must: int
    total_analyst_must: int
    total_true_positives: int
    total_false_negatives: int
    total_false_positives: int
    aggregate_must_recall: float
    aggregate_precision: float
    aggregate_false_requirement_rate: float
    average_source_page_accuracy: float
    reports: list[TenderBenchmarkReport] = Field(default_factory=list)


def _normalize_tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


def _similarity_score(a: str, b: str) -> float:
    """Compute a controlled hybrid similarity between two requirement texts."""
    na = " ".join(_TOKEN_RE.findall(a.lower()))
    nb = " ".join(_TOKEN_RE.findall(b.lower()))
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta = _normalize_tokens(a)
    tb = _normalize_tokens(b)
    if not ta or not tb:
        return 0.0
    overlap_min = len(ta & tb) / min(len(ta), len(tb))
    jaccard = len(ta & tb) / len(ta | tb)
    seq = SequenceMatcher(None, na[:400], nb[:400]).ratio()
    return max(jaccard, 0.55 * overlap_min + 0.45 * seq)


def parse_answer_key_xlsx(data: bytes, *, max_size_mb: int = 50) -> list[GoldRequirement]:
    """Parse gold-standard requirements from an answer-key XLSX workbook."""
    validate_zip_archive(data, fmt="xlsx", max_size_mb=max_size_mb, required_prefix="xl/")
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheet_name = (
            "Must Requirements" if "Must Requirements" in wb.sheetnames else wb.sheetnames[0]
        )
        ws = wb[sheet_name]
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()

    if not rows:
        return []

    gold: list[GoldRequirement] = []
    for row in rows[1:]:
        if not row or not row[0]:
            continue
        req_id = str(row[0]).strip()
        if not req_id or req_id.lower() in {"requirement id", "id"}:
            continue
        priority = str(row[1]).strip().lower() if len(row) > 1 and row[1] else "must"
        raw_page = row[2] if len(row) > 2 else None
        source_page: int | None = None
        if isinstance(raw_page, (int, float)) and int(raw_page) >= 1:
            source_page = int(raw_page)
        elif isinstance(raw_page, str) and raw_page.strip().isdigit():
            val = int(raw_page.strip())
            if val >= 1:
                source_page = val
        text = str(row[3]).strip() if len(row) > 3 and row[3] else ""
        if not text:
            continue
        gold.append(
            GoldRequirement(
                requirement_id=req_id,
                priority=priority,
                source_page=source_page,
                text=text,
            )
        )
    return gold


def get_answer_key_for_tender(
    session: Session,
    tender_document_id: UUID,
    *,
    actor: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> LibraryDocument | None:
    """Load the latest answer-key document associated with a tender (evaluation-only)."""
    require_role(
        actor,
        allowed_roles=BENCHMARK_ROLES,
        settings=settings,
        oidc_claims=oidc_claims,
        resource_name="benchmark answer keys",
    )
    stmt = (
        select(LibraryDocument)
        .where(
            LibraryDocument.associated_tender_id == tender_document_id,
            LibraryDocument.document_type == "answer_key",
            LibraryDocument.data_classification == "benchmark_confidential",
            LibraryDocument.approval_status != "archived",
        )
        .order_by(LibraryDocument.version.desc(), LibraryDocument.created_at.desc())
        .limit(1)
    )
    return session.scalar(stmt)


def evaluate_analysis_against_gold(
    *,
    analysis: TenderAnalysisResult,
    tender_title: str,
    gold_requirements: list[GoldRequirement],
    answer_key_id: UUID | None = None,
    match_threshold: float = 0.58,
    ambiguous_threshold: float = 0.42,
) -> TenderBenchmarkReport:
    """Evaluate Analyst output against gold-standard Must requirements with strict metrics."""
    gold_must = [g for g in gold_requirements if g.priority == "must"]
    analyst_must = [r for r in analysis.requirements if r.priority == RequirementPriority.MUST]
    analyst_total = len(analysis.requirements)

    # Detect duplicate normalized texts in Analyst output
    seen_norms: set[str] = set()
    duplicate_count = 0
    for req in analysis.requirements:
        norm = " ".join(_TOKEN_RE.findall(req.text.lower()))
        if norm in seen_norms:
            duplicate_count += 1
        else:
            seen_norms.add(norm)

    matched_analyst_indices: set[int] = set()
    matched_gold_indices: set[int] = set()
    ambiguous: list[AmbiguousMatch] = []
    exact_page_hits = 0

    # First pass: match each gold Must requirement to best available Analyst requirement
    for g_idx, g in enumerate(gold_must):
        best_a_idx: int | None = None
        best_score = 0.0
        for a_idx, a in enumerate(analyst_must):
            if a_idx in matched_analyst_indices:
                continue
            score = _similarity_score(g.text, a.text)
            # Small page-proximity bonus when pages align
            if g.source_page is not None and g.source_page in a.source_pages:
                score = min(1.0, score + 0.08)
            if score > best_score:
                best_score = score
                best_a_idx = a_idx

        if best_a_idx is not None and best_score >= match_threshold:
            matched_gold_indices.add(g_idx)
            matched_analyst_indices.add(best_a_idx)
            matched_req: Requirement = analyst_must[best_a_idx]
            if g.source_page is not None and g.source_page in matched_req.source_pages:
                exact_page_hits += 1
        elif best_a_idx is not None and best_score >= ambiguous_threshold:
            ambiguous.append(
                AmbiguousMatch(
                    gold_id=g.requirement_id,
                    analyst_id=analyst_must[best_a_idx].requirement_id,
                    similarity=round(best_score, 3),
                    gold_page=g.source_page,
                    analyst_page=analyst_must[best_a_idx].source_page,
                )
            )

    tp = len(matched_gold_indices)
    fn = len(gold_must) - tp
    fp = len(analyst_must) - len(matched_analyst_indices)

    must_recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    false_req_rate = fp / analyst_total if analyst_total > 0 else 0.0
    page_acc = exact_page_hits / tp if tp > 0 else 0.0

    # Annex coverage: gold items on last 25% of pages (proxy for annex pages)
    max_page = max((g.source_page or 0) for g in gold_must) if gold_must else 0
    annex_threshold = int(max_page * 0.75) if max_page >= 4 else max_page
    annex_gold = [
        (idx, g) for idx, g in enumerate(gold_must) if (g.source_page or 0) >= annex_threshold
    ]
    annex_matched = sum(1 for idx, _ in annex_gold if idx in matched_gold_indices)
    annex_cov = annex_matched / len(annex_gold) if annex_gold else 1.0

    unmatched_ids = [
        g.requirement_id for idx, g in enumerate(gold_must) if idx not in matched_gold_indices
    ]

    return TenderBenchmarkReport(
        tender_document_id=analysis.tender_document_id,
        tender_title=tender_title,
        answer_key_id=answer_key_id,
        is_provisional=False,
        gold_must_count=len(gold_must),
        analyst_must_count=len(analyst_must),
        analyst_total_count=analyst_total,
        true_positives=tp,
        false_negatives=fn,
        false_positives=fp,
        must_recall=round(must_recall, 4),
        precision=round(precision, 4),
        false_requirement_rate=round(false_req_rate, 4),
        source_page_accuracy=round(page_acc, 4),
        duplicate_count=duplicate_count,
        annex_coverage=round(annex_cov, 4),
        unmatched_gold_ids=unmatched_ids,
        ambiguous_matches=ambiguous,
    )


def evaluate_tender_from_storage(
    session: Session,
    *,
    storage: S3Storage,
    analysis: TenderAnalysisResult,
    tender_title: str,
    actor: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> TenderBenchmarkReport:
    """Load the tender's isolated answer key from S3 and compute benchmark metrics."""
    ak_doc = get_answer_key_for_tender(
        session,
        analysis.tender_document_id,
        actor=actor,
        settings=settings,
        oidc_claims=oidc_claims,
    )
    if ak_doc is None:
        return TenderBenchmarkReport(
            tender_document_id=analysis.tender_document_id,
            tender_title=tender_title,
            is_provisional=True,
        )
    data = storage.download_bytes(ak_doc.storage_key)
    gold = parse_answer_key_xlsx(data)
    return evaluate_analysis_against_gold(
        analysis=analysis,
        tender_title=tender_title,
        gold_requirements=gold,
        answer_key_id=ak_doc.id,
    )


def aggregate_benchmark_reports(
    reports: list[TenderBenchmarkReport],
) -> AggregateBenchmarkSummary:
    """Aggregate benchmark metrics across all evaluated tenders."""
    total_gold = sum(r.gold_must_count for r in reports)
    total_analyst_must = sum(r.analyst_must_count for r in reports)
    total_analyst_all = sum(r.analyst_total_count for r in reports)
    total_tp = sum(r.true_positives for r in reports)
    total_fn = sum(r.false_negatives for r in reports)
    total_fp = sum(r.false_positives for r in reports)

    agg_recall = total_tp / (total_tp + total_fn) if (total_tp + total_fn) > 0 else 0.0
    agg_prec = total_tp / (total_tp + total_fp) if (total_tp + total_fp) > 0 else 0.0
    agg_false_rate = total_fp / total_analyst_all if total_analyst_all > 0 else 0.0
    avg_page_acc = sum(r.source_page_accuracy for r in reports) / len(reports) if reports else 0.0

    return AggregateBenchmarkSummary(
        tender_count=len(reports),
        total_gold_must=total_gold,
        total_analyst_must=total_analyst_must,
        total_true_positives=total_tp,
        total_false_negatives=total_fn,
        total_false_positives=total_fp,
        aggregate_must_recall=round(agg_recall, 4),
        aggregate_precision=round(agg_prec, 4),
        aggregate_false_requirement_rate=round(agg_false_rate, 4),
        average_source_page_accuracy=round(avg_page_acc, 4),
        reports=reports,
    )
