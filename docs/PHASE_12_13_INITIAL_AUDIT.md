# Phase 12 & 13 Initial Audit and Baseline Report

**Branch**: `feature/phase-12-13-final-readiness`  
**Starting Commit**: `93455c6` (`Merge pull request #10 from arfatnoorisys/feature/audit-remediation-security-quality`)  
**Audit Date**: 2026-12-04  

---

## 1. Baseline Verification Results (Pre-Edit)

| Check | Command | Result | Details |
|---|---|---|---|
| Lockfile consistency | `uv lock --check` | **PASS** | Resolved 113 packages |
| Offline sync | `uv sync --frozen --offline` | **PASS** | Built editable package cleanly |
| Ruff lint | `uv run --no-sync ruff check .` | **PASS** | `All checks passed!` |
| Ruff format | `uv run --no-sync ruff format --check .` | **PASS** | `152 files already formatted` |
| Unit tests | `uv run --no-sync pytest tests/unit` | **PASS** | **165 passed** in 15.94s (0 failed, 0 skipped) |
| Integration tests | `uv run --no-sync pytest tests/integration` | **BLOCKED (Network/Env)** | **11 failed, 1 skipped** in 11.53s (Neon DNS unreachable in sandbox; S3 `HeadBucket` 403 Forbidden) |
| Type check (`mypy`) | `uv run --no-sync mypy` | **FAIL (Tooling)** | `mypy` binary not in `.venv` (`[dependency-groups] dev` omits `mypy`; CI uses `uv run --with mypy mypy`) |
| Import check | `import src.main; import src.ui.app; import src.graph.workflow` | **PASS** | `Imports OK` |
| Streamlit startup | `python -m streamlit run app.py --server.headless true --server.port 8599` | **PASS** | Uvicorn server started on port 8599 (`Local URL: http://localhost:8599`) |
| Alembic heads | `uv run --no-sync alembic heads` | **PASS** | Single head `b2c3d4e5f6a8` |
| Alembic history | `uv run --no-sync alembic history --indicate-current` | **BLOCKED (Network)** | Requires live DB connection (`ep-delicate-haze-beath8n2-pooler...` DNS unreachable) |

### Missing Assets Check
- Searched repository working tree and Git history (`git log --all --stat -- "*.pdf" "*.xlsx" "*.docx" "*benchmark*" "*tender*"`).
- **Confirmed absent from repository**: Original 6 tender PDFs, 6 benchmark answer keys, 6 tech lead estimates, and official Noorisys proposal/case-study source files. Historical evaluation outputs exist in `docs/research/phase-5-eval-v2-results.json` and `docs/research/phase-7-8-eval-results.json`.

---

## 2. Issue Register

| ID | Severity | Component | Finding | Evidence | Required Fix | Dependency | Status |
|---|---|---|---|---|---|---|---|
| AUD-001 | **Critical** | Auth / Ownership | `authorize_run_actor(..., require_actor=False)` and `require_actor=bool(run.created_by)` allow unauthenticated/unowned bypass when `run.created_by is None` (including Checkpoint 2 export/download context). | `src/services/approval_service.py:66-85,388`, `src/services/proposal_approval_service.py:387`, `src/services/workflow_snapshot.py:251` | Enforce `require_actor=True` in non-dev environments and fail closed on unowned runs (`run.created_by is None`) for downloads/exports and mutations; allow explicit `admin` role override where authorized. | None | Open |
| AUD-002 | **High** | RBAC / Tenant Isolation | `authorize_run_actor` and `list_runs_for_user` do not support `admin` viewing other users' runs or `evaluator` assigned scope; UI pages (`run_history.py`, `tender_analysis.py`, `upload.py`, `manage_documents.py`, `retrieval_test.py`) call `list_tenders`, `list_documents`, and `RetrievalService.search` without passing `actor` and `settings`. | `src/ui/pages/run_history.py:52`, `src/ui/pages/tender_analysis.py:1429`, `src/ui/pages/upload.py:49`, `src/ui/pages/manage_documents.py:35`, `src/ui/pages/retrieval_test.py:79` | Propagate `actor` / `auth_ctx` and `settings` across all UI pages and service queries; enforce role-based run visibility (`admin` all, `evaluator` scoped, `user` own). | None | Open |
| AUD-003 | **Critical** | AI Budget Enforcement | `reserve_budget_step` flushes inside the caller's `session` rather than committing atomically before the external provider call. A crash during or after the HTTP call rolls back the reservation. Also, if provider `usage` is `None`, `calculate_cost_usd` returns `$0.000000` without marking estimated vs confirmed cost, and post-call reconciliation does not flag/pause if actual cost exceeds budget. | `src/providers/cost_tracker.py:65,146-212`, `src/providers/router.py:183-320` | Persist budget reservation durably (or support atomic reservation commit), distinguish `estimated` vs `confirmed` cost when usage is absent, and enforce post-call budget reconciliation / pause at USD 3.00. | None | Open |
| AUD-004 | **High** | Workflow Step Limit | `reserve_budget_step` does not enforce `MAX_RUN_STEPS = 40`, while `reserve_run_step` enforces `max_steps` but not `budget_usd`. Parallel branches or direct `ProviderRouter.invoke` calls could bypass step counting if `reserve_run_step` is not invoked. | `src/providers/cost_tracker.py:146-278`, `src/agents/supervisor.py:406,1221` | Unify/enforce `max_steps=40` inside `reserve_budget_step` (or call `reserve_run_step` atomically alongside budget reservation) so restarts/concurrency/retries cannot exceed 40 steps. | None | Open |
| AUD-005 | **High** | Prompt Injection & Analyst | Requirements Analyst `v3` prompt & 4-page batching have not been verified against the 6 original tender PDFs (`v2` had `39.97%` false requirement rate and `11.11%` Gov Portal annex coverage). Prompt injection flagging must be tested against all 7 adversarial patterns. | `docs/research/phase-5-eval-v2-results.json`, `src/agents/analyst.py` | Test Analyst `v3` offline with adversarial/injection/bilingual/contradiction fixtures; record that live 6-tender benchmark is blocked pending original PDFs/answer keys. | Group A (Tender PDFs & Answer Keys) | Open |
| AUD-006 | **Medium** | CI / Tooling | `mypy` is configured in `pyproject.toml` and CI (`.github/workflows/ci.yml`), but `mypy` is not listed in `[dependency-groups] dev`, causing `uv run mypy` to fail in offline/local environments. | `pyproject.toml:27-32,53-63` | Document `uv run --with mypy mypy` or add `mypy` to dev dependencies if lockfile update is permitted (note: offline sandbox cannot resolve new PyPI packages into `uv.lock`). | None (or network for `uv.lock`) | Open |
| AUD-007 | **High** | Deployment (Render) | Missing `render.yaml` Blueprint / Render deployment configuration, health check documentation, and minimum non-free instance sizing guidance. | Repository root (`render.yaml` absent) | Create `render.yaml` with Python 3.12, `uv sync --frozen`, Streamlit port/headless config, `/_stcore/health` check, and non-free service plan guidance. | Group B (Render account/env secrets) | Open |
| AUD-008 | **High** | Documentation / Ops | Missing `docs/PRODUCTION_ENVIRONMENT_SETUP.md`, `docs/OPERATIONS_RUNBOOK.md`, `docs/ARCHITECTURE.md`, `docs/PHASE_12_ACCEPTANCE_REPORT.md`, `docs/USER_INPUT_REQUIRED.md`, and incomplete `.env.example` (missing `MAX_RUN_BUDGET_USD`, `MAX_RUN_STEPS`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS`, `MAX_UPLOAD_SIZE_MB`, OIDC settings). | `docs/`, `.env.example` | Create all required operational, environment, architecture, acceptance, and user-input docs; expand `.env.example` with placeholders only. | None | Open |
| AUD-009 | **Medium** | Logging & Observability | Structured application logging configuration is minimal; need to verify logs never leak tender text or secrets and operational metadata is clearly structured. | `src/config.py`, `src/agents/supervisor.py` | Add structured logging helper/config and verify no sensitive content in logs or Langfuse traces. | None | Open |
| AUD-010 | **High** | Acceptance & Deliverables | `deliverables/` directory structure, demo video plan, final project write-up, and E2E/crash-recovery/security evidence bundles are not yet prepared; 6-tender live acceptance is blocked on missing PDFs/answer keys/estimates. | Root directory, `docs/PROJECT_CONTEXT.md` | Prepare `deliverables/` structure with verified evidence, demo plan, and write-up; keep `proposals/` and `benchmarks/` free of fabricated data. | Group A (Original assets) | Open |
