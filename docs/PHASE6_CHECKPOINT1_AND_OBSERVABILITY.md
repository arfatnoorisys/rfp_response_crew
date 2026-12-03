# Phase 6: Human Checkpoint 1, LangGraph Integration & Langfuse Observability

## 1. Workflow Overview

Phase 6 connects the Phase 5 **Requirements Analyst** to a durable **LangGraph `StateGraph`** backed by **Neon PostgreSQL (`PostgresSaver`)** and **Langfuse Cloud** observability, pausing at **Human Checkpoint 1** before any downstream proposal work can proceed:

1. **Analyze & Persist (`analyze_and_persist`)**: Extracts tender PDF pages, executes Requirements Analyst in controlled batches, and persists `TenderAnalysisResult` and `Requirement` rows **before** entering the checkpoint.
2. **Human Checkpoint 1 (`human_checkpoint_1`)**: Calls LangGraph's native `interrupt()` and persists graph state in PostgreSQL using the run's stable `langgraph_thread_id` (`rfp-run-<run_id>`).
3. **Human Review & Decision (`src/ui/pages/checkpoint_1.py`)**:
   - Reviewer inspects, filters, and edits requirement descriptions, `must`/`should`/`informational` priority, category, and notes (`source_page` is preserved as immutable).
   - Edits increment `Run.requirements_version` and invalidate any earlier approval.
   - **Approve & Resume**: Persists `Approval(checkpoint_type="compliance_matrix", status="approved", requirements_version=...)` and resumes LangGraph via `Command(resume=...)` on the original `thread_id`.
   - **Reject**: Persists `Approval(..., status="rejected", rejection_reason=...)`, sets `Run.status = "rejected"`, and routes to `checkpoint_1_rejected` (`END`), blocking downstream execution.

## 2. LangGraph & PostgreSQL Checkpointer

- **Graph Module**: [src/graph/phase6_graph.py](../../src/graph/phase6_graph.py)
- **Checkpointer**: [src/database/checkpoint.py](../../src/database/checkpoint.py) (`PostgresSaver` with `JsonPlusSerializer(allowed_msgpack_modules=None)`).
- **Thread IDs**: Stored on `runs.langgraph_thread_id` (unique, indexed) as `rfp-run-<run_id>`. Resume operations always reuse `run.langgraph_thread_id` and never generate a new thread ID.
- **No Repeated Paid Calls**: Because `analyze_and_persist` precedes `human_checkpoint_1` and persists results before `interrupt()`, resuming via `Command(resume=...)` re-enters only `human_checkpoint_1`.
- **Approval Enforcement**: `verify_checkpoint_1_approval()` in [src/services/approval_service.py](../../src/services/approval_service.py) is the authoritative backend guard verifying `Approval.status == "approved"`, matching `run_id`, matching `requirements_version`, authorization, and non-rejected run status.

## 3. Database Migration

Alembic migration `d7a9c3e5f1b2_phase_6_checkpoint_and_approvals.py` adds:
- `runs.created_by`, `runs.langgraph_thread_id` (unique index), `runs.langfuse_trace_id`, `runs.requirements_version` (default `1`), and `'rejected'` to `ck_runs_valid_status`.
- `approvals.rejection_reason` and `approvals.requirements_version`.
- LangGraph's internal checkpoint tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) remain managed solely by `PostgresSaver.setup()`.

## 4. Langfuse Observability & Sensitive-Data Protection

- **Module**: [src/observability/langfuse_client.py](../../src/observability/langfuse_client.py)
- **Environment Variables**:
  - `LANGFUSE_PUBLIC_KEY`
  - `LANGFUSE_SECRET_KEY`
  - `LANGFUSE_BASE_URL` (with fallback to `LANGFUSE_HOST` if `LANGFUSE_BASE_URL` is unset)
- **Verification**: `check_langfuse_status()` calls `client.auth_check()` and reports safe status without leaking credentials.
- **Trace Correlation**: Every RFP run uses a deterministic 32-char W3C trace ID (`Langfuse.create_trace_id(seed=str(run_id))`) persisted on `runs.langfuse_trace_id` and `session_id=str(run_id)`.
- **Sent Metadata**: `run_id`, `agent`, `workflow_stage`, `provider`, `model`, `duration_ms`, `usage_details` (input/output/total tokens), `cost_details` (USD), `attempt_number`, `retry_count`, `requirements_version`, `decision`, and sanitized error types.
- **Intentionally Excluded**: Full tender PDF text, tender annexes, extracted requirement descriptions, system/user prompts, raw LLM completions, proposal drafts, commercial figures, PII, API keys, DB URLs, and S3 credentials.

## 5. Running Tests

```powershell
# Unit tests (no live DB or Langfuse required)
uv run --no-sync pytest tests/unit/ -v

# Integration tests (requires Neon DATABASE_URL)
uv run --no-sync pytest tests/integration/test_phase6_integration.py -v

# Opt-in live Langfuse Cloud synthetic trace verification
$env:RUN_LANGFUSE_LIVE_TEST="1"
uv run --no-sync pytest tests/integration/test_phase6_integration.py -v

# Lint & format checks
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
```
