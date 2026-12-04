"""Run Phase 5 Supervisor + Requirements Analyst across all registered tenders and evaluate."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import select

from src.agents.supervisor import run_phase5_analysis
from src.config import get_settings
from src.database.models.run import Run
from src.database.session import session_scope
from src.providers.cloudflare import CloudflareProvider
from src.providers.gemini import GeminiProvider
from src.providers.router import ProviderRouter
from src.services.benchmark_service import (
    TenderBenchmarkReport,
    aggregate_benchmark_reports,
    evaluate_tender_from_storage,
)
from src.services.library_queries import list_tenders
from src.storage.s3 import S3Storage


def main() -> None:
    """Execute Phase 5 analysis and post-hoc benchmark evaluation for all registered tenders."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default="v3", choices=["v1", "v2", "v3"])
    parser.add_argument("--out", default="docs/research/phase-5-eval-results.json")
    args = parser.parse_args()

    settings = get_settings()
    storage = S3Storage(settings)
    gemini_key = settings.google_api_key.get_secret_value() if settings.google_api_key else None
    cf_token = (
        settings.cloudflare_api_token.get_secret_value() if settings.cloudflare_api_token else None
    )
    router = ProviderRouter(
        providers={
            "gemini": GeminiProvider(api_key=gemini_key),
            "cloudflare": CloudflareProvider(
                api_token=cf_token,
                account_id=settings.cloudflare_account_id,
            ),
        },
        max_retries=6,
        retry_backoff_seconds=2.5,
    )

    with session_scope() as session:
        tenders = list_tenders(session)
        tender_infos = [(t.id, t.title, t.language) for t in tenders]

    reports: list[TenderBenchmarkReport] = []
    details: list[dict[str, object]] = []
    out_path = Path(args.out)

    for tender_id, title, lang in tender_infos:
        print(
            f"\n=== Analyzing ({args.version}): {title} ({lang}) [{tender_id}] ===",
            flush=True,
        )
        run_name = (
            f"Phase 5 Eval: {title}"
            if args.version == "v1"
            else f"Phase 5 Eval ({args.version}): {title}"
        )
        with session_scope() as session:
            existing_run = session.scalars(
                select(Run)
                .where(Run.tender_document_id == tender_id, Run.name == run_name)
                .order_by(Run.created_at.desc())
            ).first()
            outcome = run_phase5_analysis(
                session,
                storage=storage,
                router=router,
                tender_document_id=tender_id,
                run_id=existing_run.id if existing_run else None,
                run_name=run_name,
                analysis_version=args.version,
            )
            report = evaluate_tender_from_storage(
                session,
                storage=storage,
                analysis=outcome.analysis_result,
                tender_title=title,
            )
            reports.append(report)
            counts = outcome.analysis_result.count_by_priority()
            detail = {
                "tender_id": str(tender_id),
                "title": title,
                "language": lang,
                "detected_language": outcome.analysis_result.detected_language,
                "run_id": str(outcome.run_id),
                "reused_persisted_result": outcome.reused_persisted_result,
                "pages_processed": len(outcome.analysis_result.pages_processed),
                "counts": counts,
                "submission_requirements": len(outcome.analysis_result.submission_requirements),
                "deadlines": len(outcome.analysis_result.deadlines),
                "evaluation_criteria": len(outcome.analysis_result.evaluation_criteria),
                "contradictions": [
                    c.model_dump(mode="json") for c in outcome.analysis_result.contradictions
                ],
                "suspicious_instructions": [
                    s.model_dump(mode="json")
                    for s in outcome.analysis_result.suspicious_instructions
                ],
                "cost_usd": str(outcome.total_cost_usd),
                "benchmark": report.model_dump(mode="json"),
            }
            details.append(detail)
            print(
                f"  Extracted: must={counts['must']}, should={counts['should']}, "
                f"contradictions={len(outcome.analysis_result.contradictions)}, "
                f"suspicious={len(outcome.analysis_result.suspicious_instructions)}, "
                f"reused={outcome.reused_persisted_result}, cost=${outcome.total_cost_usd}",
                flush=True,
            )
            print(
                f"  Benchmark: gold_must={report.gold_must_count}, TP={report.true_positives}, "
                f"FN={report.false_negatives}, FP={report.false_positives}, "
                f"recall={report.must_recall:.2%}, precision={report.precision:.2%}, "
                f"false_rate={report.false_requirement_rate:.2%}, "
                f"page_acc={report.source_page_accuracy:.2%}",
                flush=True,
            )
            out_path.write_text(
                json.dumps({"tenders": details}, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

    summary = aggregate_benchmark_reports(reports)
    print("\n=== AGGREGATE SUMMARY ===", flush=True)
    print(
        f"Tenders={summary.tender_count}, GoldMust={summary.total_gold_must}, "
        f"TP={summary.total_true_positives}, FN={summary.total_false_negatives}, "
        f"FP={summary.total_false_positives}",
        flush=True,
    )
    print(
        f"Aggregate Must Recall={summary.aggregate_must_recall:.2%}, "
        f"Precision={summary.aggregate_precision:.2%}, "
        f"False Requirement Rate={summary.aggregate_false_requirement_rate:.2%}, "
        f"Avg Page Accuracy={summary.average_source_page_accuracy:.2%}",
        flush=True,
    )

    out_path.write_text(
        json.dumps(
            {"summary": summary.model_dump(mode="json"), "tenders": details},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"Saved detailed results to {out_path}", flush=True)


if __name__ == "__main__":
    main()
