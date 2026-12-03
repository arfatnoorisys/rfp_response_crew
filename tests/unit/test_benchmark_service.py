"""Unit tests for isolated post-analysis benchmark evaluation and metrics."""

from __future__ import annotations

import inspect
import io
from uuid import uuid4

import openpyxl

from src.agents import analyst, supervisor
from src.schemas.analysis_result import TenderAnalysisResult
from src.schemas.requirement import Requirement, RequirementPriority
from src.services.benchmark_service import (
    GoldRequirement,
    aggregate_benchmark_reports,
    evaluate_analysis_against_gold,
    parse_answer_key_xlsx,
)


def _sample_answer_key_xlsx() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Must Requirements"
    ws.append(
        [
            "Requirement ID",
            "Priority",
            "Source PDF page (1-based)",
            "Requirement text / source extract",
            "Expected benchmark handling",
        ]
    )
    ws.append(
        [
            "T1-001",
            "Must",
            3,
            "All citizen portals must conform to WCAG 2.1 Level AA accessibility.",
            "Must requirement",
        ]
    )
    ws.append(
        [
            "T1-002",
            "Must",
            12,
            "Annex C: The platform must integrate with the National Identity Verification API.",
            "Must requirement",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_answer_key_xlsx_and_compute_metrics() -> None:
    """Answer key XLSX parses cleanly and computes recall, precision, false rate, and page acc."""
    gold = parse_answer_key_xlsx(_sample_answer_key_xlsx())
    assert len(gold) == 2
    assert gold[1].source_page == 12

    tender_id = uuid4()
    analysis = TenderAnalysisResult(
        tender_document_id=tender_id,
        detected_language="en",
        requirements=[
            Requirement(
                requirement_id="REQ-001",
                text="All citizen portals MUST conform to WCAG 2.1 Level AA accessibility.",
                source_page=3,
                priority=RequirementPriority.MUST,
                category="Accessibility",
            ),
            Requirement(
                requirement_id="REQ-002",
                text="The platform must integrate with the National Identity Verification API.",
                source_page=12,
                priority=RequirementPriority.MUST,
                category="Integration",
            ),
            Requirement(
                requirement_id="REQ-003",
                text="Completely unrelated fabricated requirement about quantum blockchain.",
                source_page=5,
                priority=RequirementPriority.MUST,
                category="Other",
            ),
        ],
    )

    report = evaluate_analysis_against_gold(
        analysis=analysis,
        tender_title="Gov Portal",
        gold_requirements=gold,
    )
    assert report.gold_must_count == 2
    assert report.analyst_must_count == 3
    assert report.true_positives == 2
    assert report.false_negatives == 0
    assert report.false_positives == 1
    assert report.must_recall == 1.0
    assert round(report.precision, 4) == round(2 / 3, 4)
    assert round(report.false_requirement_rate, 4) == round(1 / 3, 4)
    assert report.source_page_accuracy == 1.0
    assert report.annex_coverage == 1.0

    summary = aggregate_benchmark_reports([report])
    assert summary.tender_count == 1
    assert summary.aggregate_must_recall == 1.0


def test_ambiguous_match_is_flagged_not_counted_as_tp() -> None:
    """Borderline candidate matches are flagged for manual review rather than credited as TP."""
    gold = [
        GoldRequirement(
            requirement_id="G-1",
            priority="must",
            source_page=4,
            text="The mobile money platform must support USSD fallback for offline transactions.",
        )
    ]
    analysis = TenderAnalysisResult(
        tender_document_id=uuid4(),
        detected_language="en",
        requirements=[
            Requirement(
                requirement_id="REQ-001",
                text=(
                    "The mobile money platform supports offline SMS alerts and basic notifications."
                ),
                source_page=4,
                priority=RequirementPriority.MUST,
                category="Functional",
            )
        ],
    )
    report = evaluate_analysis_against_gold(
        analysis=analysis,
        tender_title="Mobile Money",
        gold_requirements=gold,
        match_threshold=0.75,
        ambiguous_threshold=0.35,
    )
    assert report.true_positives == 0
    assert report.false_negatives == 1
    assert len(report.ambiguous_matches) == 1
    assert report.ambiguous_matches[0].gold_id == "G-1"


def test_benchmark_strict_isolation_from_analyst_and_supervisor() -> None:
    """Analyst and Supervisor modules must never import benchmark_service or answer_key."""
    analyst_src = inspect.getsource(analyst)
    supervisor_src = inspect.getsource(supervisor)
    assert "benchmark_service" not in analyst_src
    assert "answer_key" not in analyst_src
    assert "benchmark_service" not in supervisor_src
    assert "answer_key" not in supervisor_src
