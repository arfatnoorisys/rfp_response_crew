# Phase 5: Requirements Analyst & Minimal Deterministic Supervisor

## Overview

Phase 5 implements tender PDF extraction, structured requirement schemas, the bilingual Requirements Analyst agent, the minimal deterministic Supervisor, idempotent PostgreSQL persistence, isolated post-hoc benchmark evaluation, and a read-only compliance matrix preview in Streamlit.

## Modules

- `src/services/pdf_service.py`: Validates tender PDFs, detects encrypted/malformed/scanned-only documents, preserves 1-based physical `source_page` indices, and stores optional printed page labels separately.
- `src/schemas/requirement.py` & `src/schemas/analysis_result.py`: Pydantic v2 schemas (`Requirement`, `TenderAnalysisResult`, `SubmissionRequirement`, `TenderDeadline`, `EvaluationCriterion`, `RequirementContradiction`, `SuspiciousInstruction`) with `pending` initial status and unique `requirement_id` validation.
- `src/agents/analyst.py`: Page-aware batched Requirements Analyst (`ANALYST_PROMPT_VERSION = "v1"`) using `ProviderRouter` (`gemini-2.5-flash`), explicit `<UNTRUSTED_TENDER_EVIDENCE>` prompt-injection delimiters, English/French preservation, contradiction linking, and batch reconciliation.
- `src/graph/phase5_graph.py` & `src/agents/supervisor.py`: Minimal 2-step deterministic orchestration (`extract_pdf` -> `analyze_requirements`) with run/step state tracking, USD 3.00 budget guard, 40-step cap, and application-level paid-call idempotency.
- `src/services/requirement_service.py`: Idempotent persistence of `TenderAnalysisResult` and `Requirement` rows in Neon PostgreSQL (`alembic/versions/c4e8f1a2b3d4_phase_5_requirements_analyst.py`).
- `src/services/benchmark_service.py`: Strictly isolated evaluation-only module that parses `.xlsx` answer keys after analysis and computes Must recall, precision, false requirement rate, source-page accuracy, annex coverage, and ambiguous matches.

## Running Tests & Evaluation

```bash
# Unit tests (no live API keys or DB required)
uv run --no-sync pytest tests/unit

# Linting & formatting
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .

# Database migration
uv run --no-sync alembic upgrade head

# Live 6-tender evaluation (requires DATABASE_URL, S3_*, GOOGLE_API_KEY)
uv run --no-sync python scripts/evaluate_phase5_tenders.py
```

## Known Limitations

- **False requirement rate**: On the 6-tender live evaluation, aggregate Must recall was **95.09%** and source-page accuracy was **100.00%**, while the false requirement rate was **40.44%** because the Analyst also extracts narrative prose obligations, legal boilerplate, and submission/deadline obligations as `must` items alongside the formal numbered requirements in the answer keys.
- **Scanned PDFs**: OCR is out of scope; image-only PDFs raise `ScannedPDFUnsupportedError`.
- **Phase 6 scope**: Editable compliance matrix and Human Checkpoint 1 approval UI are deferred to Phase 6.
