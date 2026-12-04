# Architecture — RFP Response Crew

**RFP Response Crew** is a Python 3.12 modular monolith built for **Noorisys** using Streamlit, LangGraph, Google Gemini, Cloudflare Workers AI, Neon PostgreSQL (`pgvector`), S3-compatible object storage, and Langfuse.

---

## 1. High-Level System Architecture

```mermaid
flowchart LR
    UI["Streamlit UI (src/ui/)"] --> Services["Domain Services (src/services/)"]
    Services --> Graph["LangGraph Workflow (src/graph/)"]
    Graph --> Supervisor["Supervisor (src/agents/supervisor.py)"]
    Supervisor --> Analyst["Requirements Analyst"]
    Supervisor --> Researcher["Researcher (pgvector RAG)"]
    Supervisor --> Estimator["Deterministic Estimator"]
    Supervisor --> Writer["9-Section Writer"]
    Supervisor --> Reviewer["Compliance Reviewer"]
    Services --> DB["Neon PostgreSQL + pgvector (src/database/)"]
    Services --> S3["S3-Compatible Storage (src/storage/)"]
    Supervisor --> Router["ProviderRouter + Budget/Step Caps (src/providers/)"]
    Router --> Gemini["Google Gemini"]
    Router --> CF["Cloudflare Workers AI"]
    Router --> LF["Langfuse Cloud (Redacted Metadata)"]
```

---

## 2. Package Boundaries (`src/`)

| Package | Responsibility |
|---|---|
| `src/config.py` | Typed Pydantic Settings (`Settings`, `get_settings`) |
| `src/ui/` | Thin Streamlit multipage workspace; delegates all logic to `src/services/` |
| `src/graph/` | Unified LangGraph `StateGraph` (`workflow.py`, `state.py`) with `interrupt()` checkpoints |
| `src/agents/` | Six specialized agents (`supervisor`, `analyst`, `researcher`, `estimator`, `writer`, `compliance_reviewer`) |
| `src/services/` | RBAC (`auth_service`), approvals (`approval_service`, `proposal_approval_service`), PDF/ZIP validation, retrieval, estimation, proposal drafting, compliance, DOCX export |
| `src/providers/` | `ProviderRouter`, Gemini & Cloudflare adapters, embeddings, atomic budget/step reservation (`cost_tracker.py`) |
| `src/database/` | SQLAlchemy 2.x models, `session_scope()`, `PostgresSaver` checkpointer |
| `src/storage/` | `S3Storage` with key sanitization and pre/stream size validation |
| `src/observability/` | Langfuse client with strict secret/tender redaction |

---

## 3. Unified Workflow & Approval Gates

1. **Requirements Analyst**: Parses untrusted tender PDF pages (`pypdf`) in 4-page/10k-char batches with `v3` prompt, flagging prompt injections in `suspicious_instructions`.
2. **Checkpoint 1 (`human_checkpoint_1`)**: Mandatory human review and approval of the compliance matrix.
3. **Parallel Branch (`researcher` + `estimator`)**:
   - **Researcher** retrieves verified Noorisys evidence (`pgvector`), excluding `benchmark_restricted`, `quarantined`, and `tender` documents.
   - **Estimator** calculates deterministic `Decimal` hours, rates, and contingency from approved rate cards & templates.
4. **Join Gate (`join_research_and_estimation`)**: Blocks **Writer** until both parallel branches succeed.
5. **Writer ↔ Compliance Reviewer**: Generates 9-section EN/FR proposals using only approved inputs; Reviewer checks coverage, evidence, and financial consistency (max `2` correction cycles).
6. **Checkpoint 2 (`human_checkpoint_2`)**: Mandatory human approval bound to exact `proposal_version` and `review_version`.
7. **DOCX Export (`docx_export`)**: Renders formatted Word `.docx` only after Checkpoint 2 approval, uploads to S3, and enforces ownership/RBAC on download.
