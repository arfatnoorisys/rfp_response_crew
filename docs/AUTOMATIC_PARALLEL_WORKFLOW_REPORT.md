# Automatic Parallel-to-Writer Workflow Report

> Branch: `feature/automatic-parallel-to-writer`

## 1. Existing Workflow Behaviour

Previously, approving Checkpoint 1 via `resume_checkpoint_1` executed `researcher` and `estimator` in parallel and stopped at `interrupt_before = ["writer"]`, leaving the run at `current_step = "phase_8_completed"`. Users saw `Parallel Join` in the workflow graph/inspector and had to manually navigate to Proposal Draft and click a button to start Writer.

## 2. Root Cause of the Visible Parallel Join

1. `_build_workflow_for_run` in `src/agents/supervisor.py` defaulted `run_writer_after_join=False`, which replaced `writer_node` with a no-op stub and added `"writer"` to `interrupt_before`.
2. `src/ui/workflow_view.py` included `"join_research_and_estimation"` in `_NODE_ORDER` for both the live graph and the Node Inspector.
3. `src/ui/components/workflow_progress.py` derived Stage 3 completion from `join_research_and_estimation` instead of grouping `Researcher` and `Estimator` sub-statuses under Stage 3.

## 3. Backend Changes

- **`src/agents/supervisor.py`**:
  - `resume_checkpoint_1` now defaults `run_writer_after_join=True`, so Checkpoint 1 approval runs `researcher` and `estimator` concurrently, synchronizes at internal `join_research_and_estimation`, and immediately starts `writer` on the same LangGraph thread.
  - `join_node` now validates that both `load_research_result(s, run_id)` and `load_estimate_result(s, run_id)` are persisted before allowing the conditional edge `_route_after_parallel_join` to transition to `writer`.
  - `writer_node` sets `run.status = "running"` and `run.current_step = "writer"` at execution start.
  - `run_phase8_parallel` accepts `run_writer_after_join: bool = False` (preserving Phase 8 unit-test isolation while allowing UI retry recovery to pass `run_writer_after_join=True`).
- **`src/services/workflow_snapshot.py`**:
  - Projects `workflow_stage` as `"research_and_estimation"` while either parallel branch is running, and `"proposal_draft"` once Writer begins.

## 4. UI Changes

- **`src/ui/components/workflow_progress.py`**: Stage 3 (`Research & Estimation`) displays `Researcher` and `Estimator` sub-statuses directly inside the single stage card and remains `In progress` until both complete.
- **`src/ui/workflow_view.py`**: Added `include_internal: bool = True` to `build_graph_display_model`; user-facing graph and Node Inspector pass `include_internal=False` to exclude `join_research_and_estimation` and group Researcher & Estimator under `Research & Estimation`.
- **`src/ui/sections/research_estimation_section.py`**: Retry button passes `run_writer_after_join=True` so recovering a failed branch automatically continues to Writer.
- **`src/ui/pages/tender_analysis.py` & `workspace_dashboard.py`**: Added `"proposal_draft"` and `"research_and_estimation"` stage mappings.

## 5. Concurrent Execution, Synchronization & Automatic Writer Transition

- LangGraph fans out from `checkpoint_1_approved` to `researcher` and `estimator` in parallel using disjoint `RFPWorkflowState` keys (`research_*` vs. `estimation_*`).
- LangGraph's fan-in waits deterministically for both edges to arrive at internal `join_research_and_estimation`.
- `join_node` validates both persisted PostgreSQL outputs (`research_result` and `estimation_result`) and transitions via `_route_after_parallel_join` directly into `writer` without user intervention or extra LLM calls.

## 6. Failures, Retries & Crash Recovery

- If either `researcher` or `estimator` fails, `join_node` sets `parallel_execution_status = "partial_completed"` (or `"failed"`), `current_step = "parallel_retry_required"`, and routes to `END` so Writer never starts.
- On retry (`run_phase8_parallel(..., run_writer_after_join=True)`), completed `RunStep` records and persisted results are reused without repeating paid AI calls; only the incomplete branch executes, after which Writer starts automatically.

## 7. Tests Executed

- `uv run ruff check .`
- `uv run ruff format --check .`
- `uv run pytest -q tests/unit/` (including `tests/unit/test_automatic_parallel_to_writer.py`)

## 8. Remaining Limitations

- Live end-to-end execution against external Gemini/Neon/S3 services requires configured `.env` credentials and was not run in this offline unit-test pass.
