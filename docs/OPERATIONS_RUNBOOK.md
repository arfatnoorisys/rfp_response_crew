# Operations Runbook — RFP Response Crew

Practical procedures for operating, monitoring, and recovering **RFP Response Crew** in production.

---

## 1. Health & Monitoring Surfaces

- **HTTP Health Endpoint**: `GET /_stcore/health` (returns HTTP `200` when Streamlit/Uvicorn is healthy).
- **In-App Workflow Telemetry**: The **Tender Analysis Workspace** (`src/ui/pages/tender_analysis.py`) and **Run History** (`src/ui/pages/run_history.py`) display:
  - Current run status (`running`, `awaiting_approval`, `completed`, `failed`, `rejected`)
  - Current workflow stage and node-level status (`requirements_analyst`, `human_checkpoint_1`, `researcher`, `estimator`, `writer`, `compliance_reviewer`, `human_checkpoint_2`, `docx_export`)
  - Step count vs. `40`-step cap (`run_steps`)
  - Total AI spend vs. `USD 3.00` cap (`total_cost_usd`)
  - Sanitized error summaries (never raw SQL, secrets, or tender text)
- **Langfuse Traces**: Operational metadata only (`run_id`, `agent_name`, `model`, token counts, cost, duration, `cost_status`). Tender text, requirements, and proposal content are redacted/excluded.

---

## 2. Incident Procedures

### A. Application Restart / Render Redeploy
- **Impact**: In-flight HTTP requests abort, but all completed LangGraph checkpoints (`PostgresSaver`) and completed `run_steps` remain persisted in Neon PostgreSQL.
- **Recovery**:
  1. Reopen the app and navigate to **Run history** → select the run → open **Tender Analysis Workspace**.
  2. Click **Resume** for the interrupted stage. Completed `idempotency_key` steps are reused without repeating paid AI calls.

### B. Failed Run Recovery
1. Check the sanitized error banner in the **Tender Analysis Workspace** or inspect application logs for the `run_id`.
2. Verify whether the failure was transient (provider timeout/rate limit) or terminal (invalid PDF, missing active rate card/template).
3. Fix any missing business configuration (e.g., activate a Rate Card or Proposal Template as Admin) and resume the run using the **same** `run_id` / `langgraph_thread_id`.

### C. Database Connection Failure
1. Verify Neon database status and ensure `DATABASE_URL` includes `?sslmode=require`.
2. Verify connectivity from the environment:
   ```bash
   uv run alembic current
   ```
3. SQLAlchemy uses `pool_pre_ping=True` (`src/database/engine.py`) to recover stale pooled connections automatically.

### D. S3 Storage Failure
1. Verify `S3_ENDPOINT_URL` (must be `https://` in production), `S3_BUCKET_NAME`, `S3_REGION`, and IAM credentials.
2. Confirm the bucket exists and is private; check for `NoSuchBucket` or `AccessDenied` in UI/logs.

### E. AI Provider Outage (Gemini / Cloudflare)
1. Check Google AI Studio / Cloudflare Workers AI status.
2. Completed batch steps remain cached in `run_steps` by `idempotency_key`. Once the provider recovers, resuming the run continues from the first uncompleted batch.

### F. AI Cost Limit Reached (`USD 3.00`)
- **Behaviour**: `reserve_budget_step` raises `BudgetExceededError` before any call that would exceed `MAX_RUN_BUDGET_USD` (`3.00`), pausing the run safely.
- **Action**: Review `run_steps` cost breakdown in the workspace. Do **not** raise `MAX_RUN_BUDGET_USD` globally without approval; if an exceptional tender requires higher spend, an Admin may review and authorize a new run or scoped override.

### G. Stuck Workflow / Pending Approval
- **Checkpoint 1 / Checkpoint 2**: Runs in `awaiting_approval` remain paused indefinitely until the authenticated owner (or Admin) approves or rejects in the workspace.
- **Stale Approval**: Editing requirements invalidates Checkpoint 1; regenerating a draft or review invalidates Checkpoint 2. Re-approve the latest version to proceed.

### H. Alembic Migration Failure
1. **Never** run destructive SQL (`DROP TABLE`, `TRUNCATE`) on production Neon.
2. Inspect current state:
   ```bash
   uv run alembic heads
   uv run alembic current
   ```
3. Fix the migration script or database state and re-run:
   ```bash
   uv run alembic upgrade head
   ```

### I. User Access / RBAC Issue
1. Confirm the user is signing in via OIDC (`st.user.is_logged_in == True`).
2. Verify `ADMIN_USERS`, `EVALUATOR_USERS`, or the OIDC `roles` claim (`OIDC_ROLE_CLAIM`).
3. Remember: **Admins** manage rate cards, estimation templates, proposal templates, and view all runs; **Evaluators** access benchmark management; **Users** access only their own runs and shared/own library documents.
