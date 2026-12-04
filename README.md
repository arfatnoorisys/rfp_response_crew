# RFP Response Crew

Multi-agent AI system for **Noorisys** that transforms government, banking, and enterprise tender documents (RFPs) into structured, verifiable first-draft Word proposals.

## Current Implementation Status

**Phase 9: Writer Agent & Proposal Generation Service (Implemented on `feature/phase-9-writer`)**

- Implemented: `src/` modular-monolith layout, Python 3.12 + `uv` environment, typed Pydantic Settings (`python-dotenv`), Neon PostgreSQL + `pgvector` + SQLAlchemy 2.x models, Alembic migrations, `langgraph-checkpoint-postgres` (`PostgresSaver`) persistence, `boto3` S3-compatible storage client, `src/providers/` (Google Gemini + Cloudflare Workers AI + `gemini-embedding-001` multilingual embeddings), Phase 4 Knowledge Library, unified LangGraph `StateGraph` (`src/graph/workflow.py`, `src/graph/state.py`) with deterministic Supervisor (`src/agents/supervisor.py`), Requirements Analyst (`src/agents/analyst.py`), real Human Checkpoint 1 `interrupt` / `Command(resume=...)` (`src/services/approval_service.py`), parallel Researcher (`src/agents/researcher.py`) & deterministic Estimator (`src/agents/estimator.py`) branches with join & crash recovery, **Phase 9 Writer Agent (`src/agents/writer.py`) & Proposal Generation Service (`src/services/proposal_service.py`)** producing 9-section EN/FR structured proposals (`src/schemas/proposal.py`) with strict source/claim/financial/compliance controls, versioning, and idempotency, Langfuse tracing (`src/observability/langfuse_client.py`), and shared Tender Analysis Workspace (`src/ui/pages/tender_analysis.py`, `src/ui/workflow_view.py`).
- Not yet implemented: Compliance Reviewer, Human Checkpoint 2, and `.docx` export (Phases 10–13).

## Technology Stack

- **Runtime & Packaging**: Python 3.12, `uv`
- **UI**: Streamlit
- **Configuration**: Pydantic Settings, `python-dotenv`
- **Quality & Testing**: Ruff, `pytest`, `pytest-cov`
- **Planned (Phases 2–13)**: LangGraph, Google Gemini, Cloudflare Workers AI, Neon PostgreSQL + `pgvector`, S3-compatible storage, Langfuse, `pypdf`, `python-docx`, Render

## Prerequisites

- Git
- [`uv`](https://docs.astral.sh/uv/) installed

## Python & Virtual Environment (`.venv`) Setup

The repository pins Python `3.12` via `.python-version` and locks dependencies in `uv.lock`.

1. **Create `.env` from the template:**
   - **Windows PowerShell:**
     ```powershell
     Copy-Item .env.example .env
     ```
   - **macOS / Linux:**
     ```bash
     cp .env.example .env
     ```

2. **Create `.venv` and install locked dependencies (Python 3.12):**
   ```bash
   uv sync --frozen
   ```
   `uv sync --frozen` automatically creates the `.venv/` virtual environment with Python 3.12 and installs all locked runtime and development dependencies.

3. **Activate `.venv` (optional — `uv run` uses `.venv` automatically):**
   - **Windows PowerShell:**
     ```powershell
     .\.venv\Scripts\Activate.ps1
     ```
   - **macOS / Linux:**
     ```bash
     source .venv/bin/activate
     ```

## Environment Configuration

Copy `.env.example` to `.env` for local development. Phase 1 starts cleanly with no external API keys or database credentials. Future-phase variables (`GOOGLE_API_KEY`, `CLOUDFLARE_API_TOKEN`, `DATABASE_URL`, `S3_*`, `LANGFUSE_*`, `SECRET_KEY`) remain optional until their respective phases are implemented. Never commit `.env` or real secrets.

## Running the Application

Using `uv` (recommended — works with or without activating `.venv`):

```bash
uv run streamlit run app.py
```

Or, if `.venv` is already activated:

```bash
streamlit run app.py
```

Then open the local URL printed by Streamlit (typically `http://localhost:8501`).

## Running Tests

```bash
uv run pytest
```

Integration tests under `tests/integration/` automatically skip if `DATABASE_URL` or `S3_BUCKET_NAME` is not configured.

## Database, Storage, Providers & Knowledge Library (Phases 2–4)

See [docs/DATABASE.md](docs/DATABASE.md), [docs/STORAGE.md](docs/STORAGE.md), [docs/PROVIDERS.md](docs/PROVIDERS.md), and [docs/KNOWLEDGE_LIBRARY.md](docs/KNOWLEDGE_LIBRARY.md) for full details.

```bash
# Apply Alembic database migrations (requires DATABASE_URL)
uv run alembic upgrade head
uv run alembic current
uv run alembic history
```

## Running Ruff

```bash
uv run ruff check .
uv run ruff format --check .
```

## Repository Structure

```text
rfp_response_crew/
├── .github/workflows/       # GitHub Actions CI
├── docs/
│   ├── PROJECT_CONTEXT.md   # Canonical project context & 13-phase roadmap
│   └── research/            # Primary-source technical research notes
├── scripts/                 # Operational scripts (future phases)
├── src/
│   ├── config.py            # Typed Pydantic Settings
│   ├── main.py              # Application bootstrap & status
│   ├── ui/                  # Streamlit UI layer & live workflow visualization
│   ├── agents/              # Supervisor, Requirements Analyst, Researcher, Estimator
│   ├── graph/               # Unified LangGraph StateGraph (state.py, workflow.py)
│   ├── providers/           # AI providers & cost tracking (USD 3.00 / 40-step cap)
│   ├── database/            # Neon PostgreSQL + pgvector + PostgresSaver
│   ├── services/            # Deterministic business logic & approvals
│   ├── storage/             # S3-compatible storage
│   ├── schemas/             # Pydantic domain schemas (future)
│   └── observability/       # Langfuse tracing (future)
├── tests/
│   ├── conftest.py
│   ├── unit/
│   └── integration/
├── .env.example
├── .gitignore
├── .python-version
├── AGENTS.md
├── app.py                   # Thin Streamlit launcher
├── pyproject.toml
├── README.md
└── uv.lock
```

## Key Documentation & Skills

- [AGENTS.md](AGENTS.md) — Engineering rules, agent boundaries, security rules, and workflow conventions.
- [docs/PROJECT_CONTEXT.md](docs/PROJECT_CONTEXT.md) — Canonical project scope, constraints, deployment direction, and 13-phase roadmap.
- **Antigravity Skills** (managed via Antigravity's native skill system in `~/.agents/skills/`):
  - `ponytail`
  - `research`
  - `codebase-design`
  - `improve-codebase-architecture`
  - `code-review`
  - `frontend-design`
  - `developing-with-streamlit`

## Phase Roadmap

1. **Phase 1**: Project Foundation *(complete)*
2. **Phase 2**: Core Domain Schemas & Configuration
3. **Phase 3**: Neon PostgreSQL & `pgvector` Setup
4. **Phase 4**: S3 Storage & PDF Tender Ingestion
5. **Phase 5**: AI Providers (Gemini / Cloudflare) & USD 3 Cost Cap
6. **Phase 6**: Langfuse Observability
7. **Phase 7**: Knowledge Base & Researcher Agent
8. **Phase 8**: Requirements Analyst & Compliance Matrix
9. **Phase 9**: Deterministic Estimator Agent
10. **Phase 10**: Writer & Compliance Reviewer Agents
11. **Phase 11**: LangGraph Orchestration & Two Human Approval Gates
12. **Phase 12**: `.docx` Export & Full Streamlit Proposal Workspace
13. **Phase 13**: End-to-End Verification & Render Deployment

## Render Deployment Readiness

The production hosting target is **Render** (native Python + `uv` runtime, no Dockerfiles).

- **Python version**: Pinned via `.python-version` (`3.12`).
- **Build command**: `uv sync --locked`
- **Start command**:
  ```bash
  uv run --no-sync streamlit run app.py --server.address 0.0.0.0 --server.port $PORT --server.headless true
  ```
- **Environment variables**: Configure secrets in the Render service dashboard when deploying later phases.

## Known Limitations

- Phase 1 provides only the project foundation, typed configuration, and a minimal Streamlit status interface.
- Tender upload, AI agent execution, vector retrieval, pricing estimation, and Word export are not yet implemented.
