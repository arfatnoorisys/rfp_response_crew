"""Run Phase 7 & 8 Researcher + Estimator in parallel across all 6 tenders and evaluate."""

from __future__ import annotations

import io
import json
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import openpyxl
from sqlalchemy import select

from src.agents.supervisor import run_phase8_parallel
from src.config import get_settings
from src.database.models.library_document import LibraryDocument
from src.database.session import session_scope
from src.providers.router import ProviderRouter
from src.services.approval_service import approve_checkpoint_1, get_checkpoint_1_approval
from src.services.library_queries import list_tenders
from src.services.requirement_service import get_latest_run_for_tender
from src.services.retrieval import RetrievalService
from src.storage.s3 import S3Storage

_TARGET_TENDERS = (
    "Government services portal",
    "Mobile-money app",
    "Hospital management system",
    "Logistics tracking platform",
    "E-commerce marketplace",
    "AI customer-support chatbot",
)


def _extract_tech_lead_total_usd(
    storage: S3Storage,
    *,
    tender_id: UUID,
) -> tuple[Decimal | None, str | None]:
    """Load isolated tech_lead_estimate XLSX from S3 and extract Estimated total (USD)."""
    with session_scope() as s:
        doc = s.scalars(
            select(LibraryDocument)
            .where(
                LibraryDocument.associated_tender_id == tender_id,
                LibraryDocument.document_type == "tech_lead_estimate",
                LibraryDocument.data_classification == "benchmark_confidential",
                LibraryDocument.approval_status != "archived",
            )
            .order_by(LibraryDocument.version.desc())
            .limit(1)
        ).first()
    if doc is None:
        return None, None
    data = storage.download_bytes(doc.storage_key)
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb["Estimate Summary"]
        for row in ws.iter_rows(values_only=True):
            if row and row[0] and "estimated total" in str(row[0]).lower():
                return Decimal(str(row[1])), doc.title
    finally:
        wb.close()
    return None, doc.title


def main() -> None:
    """Execute Phase 8 parallel workflow for all 6 tenders and compare against benchmarks."""
    settings = get_settings()
    storage = S3Storage(settings)
    router = ProviderRouter.from_settings(settings)
    retrieval_svc = RetrievalService(settings=settings)
    actor = "eval-reviewer@noorisys.local"

    with session_scope() as s:
        tenders = [t for t in list_tenders(s) if t.title in _TARGET_TENDERS]

    results: list[dict[str, Any]] = []
    within_25_count = 0

    for tender in tenders:
        with session_scope() as s:
            run = get_latest_run_for_tender(s, tender.id)
            if run is None:
                print(f"SKIP {tender.title}: no Phase 5/6 run found.")
                continue
            approval = get_checkpoint_1_approval(s, run.id)
            if approval is None or approval.status != "approved":
                approve_checkpoint_1(
                    s,
                    run_id=run.id,
                    actor=run.created_by or actor,
                    comments="Approved for Phase 7-8 six-tender evaluation",
                    expected_version=run.requirements_version or 1,
                )
            run_id = run.id
            effective_actor = run.created_by or actor

        outcome = run_phase8_parallel(
            run_id=run_id,
            router=router,
            retrieval_service=retrieval_svc,
            actor=effective_actor,
            session_factory=session_scope,
            settings=settings,
        )

        tl_total, tl_title = _extract_tech_lead_total_usd(storage, tender_id=tender.id)
        agent_total = outcome.estimate_result.total_cost_usd if outcome.estimate_result else None
        deviation_pct: float | None = None
        within_25 = False
        if tl_total and agent_total is not None and tl_total > 0:
            deviation_pct = float(abs(agent_total - tl_total) / tl_total * Decimal("100"))
            within_25 = deviation_pct <= 25.0
            if within_25:
                within_25_count += 1

        ev_count = len(outcome.research_result.evidence_items) if outcome.research_result else 0
        warn_count = (
            len(outcome.research_result.missing_evidence_warnings) if outcome.research_result else 0
        )
        mod_count = len(outcome.estimate_result.modules) if outcome.estimate_result else 0
        hours = float(outcome.estimate_result.total_hours) if outcome.estimate_result else 0.0

        row = {
            "tender_id": str(tender.id),
            "tender_title": tender.title,
            "language": tender.language,
            "run_id": str(run_id),
            "research_status": outcome.research_status,
            "estimation_status": outcome.estimation_status,
            "parallel_execution_status": outcome.parallel_execution_status,
            "evidence_count": ev_count,
            "missing_evidence_warnings": warn_count,
            "unsupported_areas": (
                outcome.research_result.unsupported_areas if outcome.research_result else []
            ),
            "module_count": mod_count,
            "total_hours": hours,
            "agent_total_usd": float(agent_total) if agent_total is not None else None,
            "tech_lead_total_usd": float(tl_total) if tl_total is not None else None,
            "tech_lead_doc": tl_title,
            "deviation_pct": round(deviation_pct, 2) if deviation_pct is not None else None,
            "within_25_pct": within_25,
            "run_ai_cost_usd": float(outcome.total_cost_usd),
        }
        results.append(row)
        print(
            f"{tender.title} ({tender.language}): status={outcome.parallel_execution_status}, "
            f"ev={ev_count}, warn={warn_count}, hrs={hours:.1f}, "
            f"agent=${row['agent_total_usd']}, tl=${row['tech_lead_total_usd']}, "
            f"dev={row['deviation_pct']}%, within_25={within_25}"
        )

    out_path = Path("docs/research/phase-7-8-eval-results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "evaluated_count": len(results),
                "within_25_pct_count": within_25_count,
                "results": results,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nSaved evaluation to {out_path} ({within_25_count}/{len(results)} within 25%).")


if __name__ == "__main__":
    main()
