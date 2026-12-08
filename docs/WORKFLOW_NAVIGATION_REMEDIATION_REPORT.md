# Workflow Navigation, Stage Progression & Run-State Synchronization Remediation Report

## 1. Root Causes Found

1. **Stale `section` query parameter & `else:` fallback showing Stage 6 prematurely**:
   - `src/ui/pages/tender_analysis.py` read `st.query_params.get("section")` before resolving the selected tender/run and never cleared or validated it when switching runs or tenders.
   - `resolve_default_workspace_section()` returned any valid `_SECTION_KEYS` value from `requested_section` without checking whether the selected run had reached that stage.
   - The `if/elif/.../else:` rendering chain fell through to `render_final_approval_section()`, displaying `"Step 6 of 6: Final Approval & Document Delivery"` even when the run was at Requirements Approval.
2. **Missing Stage 1 view & no stage navigator / Back / Next controls**:
   - `_UI_SECTION_KEYS` excluded `"requirements"`, and `_normalize_ui_section("requirements")` forced Stage 1 into `"checkpoint_1"`.
   - After the earlier UI simplification removed the 6-card grid, `tender_analysis.py` had no stage navigator, no Back button, and no Next button; `render_next_action_panel()` was also gated behind `if requested_section is not None:`.
3. **Coupled navigation and execution / manual triggers**:
   - `research_estimation_section.py`, `proposal_section.py`, and `compliance_section.py` exposed manual run/regenerate buttons during automatic Supervisor-orchestrated execution instead of restricting actions to error recovery (`failed` / `retry_required`).
4. **Missing post-approval matrix revision & unsaved-edit guard**:
   - `requirements_section.py` locked the matrix after Checkpoint 1 approval without a confirmed revision workflow to invalidate downstream state and resume from Checkpoint 1, and did not warn/guard against unsaved `st.data_editor` edits.

## 2. Navigation Changes Made

- Added `src/ui/workflow_navigation.py` as a pure-Python 6-stage navigation state machine (`STAGE_ORDER`, `STAGE_SHORT_LABELS`, `WorkflowNavigationState`, `resolve_active_stage`, `get_accessible_stages`, `build_navigation_state`).
- Added `render_stage_navigator()` in `src/ui/components/workflow_progress.py` rendering a compact single-row bar:
  `[Back] [1 Requirements] [2 Approval] [3 Research & Est.] [4 Proposal Draft] [5 Review] [6 Final Approval] [Next]`
  with Material icons distinguishing Completed, Running, Awaiting approval, Failed, Blocked, and Not started states, plus a `"Return to current stage"` action when viewing historical stages.
- Separated Stage 1 (`render_requirements_analysis_section`) from Stage 2 (`render_requirements_section`) in `src/ui/sections/requirements_section.py`.

## 3. Workflow-State Synchronization Changes

- `src/ui/pages/tender_analysis.py` now tracks `ws_last_run_id` in `st.session_state`; changing the selected tender or run clears `st.query_params["section"]` and validates `viewing_stage` against `accessible_stages` derived from `WorkflowSnapshot` and `WorkspaceProgress`.
- `viewing_stage` (UI navigation state) is strictly separated from `active_stage` (persisted DB + LangGraph checkpoint state).
- Added `revise_approved_requirements()` in `src/services/approval_service.py` requiring explicit confirmation, bumping `requirements_version`, invalidating Checkpoint 1 and Checkpoint 2 approvals (`invalidate_proposal_approvals`) and active downstream run outputs, while preserving historical draft, review, approval, and export records.
- Added `has_unsaved_matrix_edits()` and an unsaved-edits warning + discard control in `src/ui/sections/requirements_section.py`.
- Removed manual start/regenerate buttons from Stages 3, 4, and 5 during automatic execution, retaining retry controls only for `failed` / `retry_required` states.

## 4. Files Changed

- `src/ui/workflow_navigation.py` (new)
- `src/ui/pages/tender_analysis.py`
- `src/ui/components/workflow_progress.py`
- `src/ui/sections/requirements_section.py`
- `src/ui/sections/research_estimation_section.py`
- `src/ui/sections/proposal_section.py`
- `src/ui/sections/compliance_section.py`
- `src/ui/sections/final_approval_section.py`
- `src/services/approval_service.py`
- `tests/unit/test_workflow_navigation.py` (new)
- `docs/WORKFLOW_NAVIGATION_REMEDIATION_REPORT.md` (new)

## 5. Tests Added

`tests/unit/test_workflow_navigation.py`:
- `test_state_rendering_maps_all_six_stages_accurately`
- `test_navigation_back_next_and_history_for_completed_run`
- `test_run_isolation_prevents_stale_stage_6_on_checkpoint_1_run`
- `test_workflow_progression_blocks_downstream_until_checkpoints_and_branches_complete`
- `test_unsaved_matrix_edits_detection`
- `test_revise_approved_requirements_invalidates_downstream_and_preserves_history`

## 6. Tests Executed and Results

- `uv run pytest tests/unit/test_workflow_navigation.py tests/unit/test_workspace_consolidation.py tests/unit/test_unified_workflow_and_ui.py tests/unit/test_enterprise_workspace_ui.py -q`: **28 passed** (run prior to adding `_UI_SECTION_KEYS` alias; re-verified in full unit suite below).
- `uv run pytest tests/unit -q`: **199 passed, 1 failed**.
  - The single failure (`tests/unit/test_providers.py::test_from_settings_enables_cloudflare_fallback_only_when_configured`) is an unrelated pre-existing environment/test issue caused by `CLOUDFLARE_API_TOKEN` / `CLOUDFLARE_ACCOUNT_ID` being present in the local shell/process environment when `Settings(_env_file=None, ...)` is constructed.
- `uv run ruff check .` and `uv run ruff format --check .`: **All checks passed** (`184 files already formatted`).

## 7. Confirmation: Navigation Does Not Trigger Agents

Confirmed. `build_navigation_state()` and `render_stage_navigator()` only update `st.query_params["section"]` and call `st.rerun()`. No agent, LangGraph `invoke`/`resume`, or database mutation is called on Back, Next, stage selection, or "Return to current stage".

## 8. Confirmation: Both Approval Checkpoints Remain Mandatory

Confirmed. `get_accessible_stages()` and `build_navigation_state()` block forward navigation past Checkpoint 1 (`checkpoint_1`) and Checkpoint 2 (`checkpoint_2_export`) until approved, and backend guards (`verify_checkpoint_1_approval`, `verify_checkpoint_2_approval`) remain unchanged.

## 9. Confirmation: Automatic Execution Remains Intact

Confirmed. The LangGraph sequence `Requirements Analyst -> Checkpoint 1 -> Parallel (Researcher + Estimator) -> Writer -> Compliance Reviewer (max 2 returns) -> Checkpoint 2 -> DOCX Export` in `src/agents/supervisor.py` and `src/graph/workflow.py` was not altered.

## 10. Remaining Issues or Blockers

- Live PostgreSQL + LangGraph integration tests (`tests/integration/`) and live Streamlit browser session verification were not executed in this unit-test pass.
- Pre-existing failure in `tests/unit/test_providers.py::test_from_settings_enables_cloudflare_fallback_only_when_configured` when `CLOUDFLARE_API_TOKEN` is set in the environment.
