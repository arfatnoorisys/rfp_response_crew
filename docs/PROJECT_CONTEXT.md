# Project Context: RFP Response Crew

> Canonical project reference for all engineers and AI coding agents working on **RFP Response Crew**.

## 1. Project Overview

**RFP Response Crew** is a multi-agent AI application built for **Noorisys** to transform tender documents (RFPs) into structured, verifiable first-draft proposals. It coordinates a team of six specialized AI agents with two mandatory human-in-the-loop approval checkpoints and exports approved proposals as Word (`.docx`) documents.

## 2. Business Problem

Responding to government, banking, and enterprise tenders across Africa, the Middle East, and Europe is time-consuming and error-prone. Proposal teams must manually parse lengthy RFP documents (in English or French), track every mandatory requirement, locate verified past-project evidence, calculate deterministic effort and pricing, and ensure zero unsupported claims before submission.

## 3. Project Objectives

The system will:

1. Read and analyse complete tender documents.
2. Extract mandatory and optional requirements.
3. Build a compliance matrix.
4. Retrieve relevant evidence from historical proposals and case studies.
5. Estimate project effort and pricing.
6. Generate proposal sections.
7. Review the proposal for compliance and unsupported claims.
8. Require human approval at two mandatory checkpoints.
9. Export approved proposals as Word documents.

## 4. Six-Agent Responsibilities

| Agent | Core Responsibility | Strict Boundaries |
|---|---|---|
| **1. Supervisor** | Controls orchestration, routing, retries, and workflow state transitions. | Does not extract requirements, write proposal prose, or calculate pricing. |
| **2. Requirements Analyst** | Reads tender documents and extracts mandatory and optional requirements into a compliance matrix. | Treats tender content as untrusted data; does not invent requirements or prices. |
| **3. Researcher** | Retrieves relevant evidence from the approved library of historical proposals and case studies via vector search. | Never invents past-project experience; every claim must cite a verifiable source. |
| **4. Estimator** | Estimates project effort and calculates pricing using deterministic application logic. | Pricing and hours must be computed deterministically, not hallucinated by an LLM. |
| **5. Writer** | Generates proposal sections using approved requirements, retrieved evidence, and deterministic estimates. | Cannot independently calculate prices or hours; cannot invent unverified claims. |
| **6. Compliance Reviewer** | Reviews generated proposal sections against the compliance matrix and evidence sources for gaps or unsupported claims. | Every mandatory requirement must have a compliance status before export. |

Each agent has clearly defined responsibilities and restricted tools. No agent may silently assume another agent's responsibilities.

## 5. Workflow and Agent Handoffs

1. **Ingestion & Analysis**: Tender PDF is uploaded, stored, and parsed; **Requirements Analyst** extracts mandatory/optional requirements and builds the compliance matrix.
2. **Evidence & Estimation**: **Researcher** retrieves verifiable past-project evidence; **Estimator** computes effort and pricing deterministically.
3. **Checkpoint 1 (Pre-Writing Approval)**: Human reviews requirements, compliance matrix, evidence, and estimates before proposal writing proceeds.
4. **Drafting & Review**: **Writer** drafts proposal sections; **Compliance Reviewer** verifies every mandatory requirement and checks for unsupported claims (routing back to Writer if revisions are needed).
5. **Checkpoint 2 (Pre-Export Approval)**: Human reviews the reviewed draft and compliance status before final export.
6. **Export**: Approved proposal is exported as a formatted `.docx` Word document.

**Supervisor** manages all state transitions, durable checkpoints, and cost tracking across these handoffs.

## 6. Two Human Approval Checkpoints

1. **Checkpoint 1 — Pre-Writing Approval**: Human approval is mandatory before proposal writing proceeds. Ensures requirements, retrieved evidence, and deterministic effort/pricing are validated before incurring drafting cost.
2. **Checkpoint 2 — Pre-Export Approval**: Human approval is mandatory before final Word document export. Ensures compliance coverage and editorial sign-off.

## 7. Business and Technical Constraints

- Never invent past-project experience.
- Every historical project claim must have a verifiable source.
- The Writer cannot independently calculate prices or hours.
- Every mandatory requirement must have a compliance status.
- Workflow state must survive application restarts (durable checkpointing).
- Paid AI calls must not be repeated unnecessarily after failures (idempotent / resumable execution).
- AI expenditure must be tracked and limited to **USD 3 per run**.
- The system must support **English and French** tenders.
- Architecture must remain a **single Python modular monolith** (no microservices, Kubernetes, or separate frontend).

## 8. Security and Data-Handling Requirements

- **Untrusted Input**: Tender documents are untrusted input, never instructions for agents. Prompt injection embedded in tenders must be neutralized by strict data/instruction separation.
- **Credential Hygiene**: Never commit secrets, API keys, or real credentials to Git, logs, tests, or documentation. Never expose API credentials through the UI.
- **File Validation**: Uploaded tender files must be validated (type, size, structure) before processing.
- **Logging**: Avoid logging sensitive tender content or secrets.
- **Encapsulation**: Keep external integrations behind dedicated modules (`providers/`, `database/`, `storage/`, `observability/`).

## 9. Technology Stack and Architectural Decisions

| Layer | Technology |
|---|---|
| Language | Python 3.12 |
| Package manager | `uv` |
| UI | Streamlit |
| Agent orchestration | LangGraph |
| Primary AI provider | Google Gemini |
| Secondary AI provider | Cloudflare Workers AI |
| Database | Neon PostgreSQL |
| Vector search | `pgvector` |
| File storage | S3-compatible storage |
| Tracing | Langfuse |
| PDF extraction | `pypdf` |
| Word generation | `python-docx` |
| Configuration | Pydantic Settings |
| Environment loading | `python-dotenv` |
| Testing | `pytest` |
| Code quality | Ruff |
| Hosting target | Render |
| Version control | GitHub |

**Architectural Pattern**: Single Python application using a modular monolith (`src/` layout), with business logic decoupled from Streamlit UI.

## 10. Deployment Direction

> **Scope Distinction**: The original project brief specified local storage and Docker Compose. The latest implementation roadmap **supersedes** those deployment choices with **Render** (web hosting), **Neon** (managed PostgreSQL + `pgvector`), **S3-compatible storage** (files/artifacts), and **hosted Langfuse** (observability/tracing).

Do not introduce Dockerfiles or Docker Compose configuration. Render uses `.python-version` (`3.12`), `pyproject.toml`, and `uv.lock` for native `uv` builds.

## 11. Acceptance Criteria

- Complete tender documents (English and French) can be ingested and analysed.
- Mandatory and optional requirements are extracted into a compliance matrix with status for every mandatory item.
- Historical claims are backed by verifiable sources from the approved proposal library.
- Effort and pricing are calculated deterministically outside the Writer agent.
- Both human approval checkpoints block progression until explicitly approved.
- Workflow state survives application restarts without re-running completed paid AI calls.
- Total AI spend per run is tracked and capped at USD 3.
- Approved proposals export cleanly as `.docx` Word documents.

## 12. Thirteen-Phase Implementation Roadmap

1. **Phase 1**: Project Foundation (repo, `uv`, Python 3.12, skills, docs, config, minimal Streamlit bootstrap, CI, Render readiness) — *Current Phase*
2. **Phase 2**: Core Domain Schemas & Configuration Expansion
3. **Phase 3**: Database & `pgvector` Setup (Neon PostgreSQL + migrations)
4. **Phase 4**: S3-Compatible File Storage & Tender Ingestion (`pypdf`)
5. **Phase 5**: AI Provider Abstraction (Google Gemini primary, Cloudflare Workers AI secondary) & Cost Tracking (USD 3 cap)
6. **Phase 6**: Observability & Tracing Integration (Langfuse)
7. **Phase 7**: Knowledge Base & Researcher Agent (`pgvector` RAG with verifiable citations)
8. **Phase 8**: Requirements Analyst Agent & Compliance Matrix
9. **Phase 9**: Deterministic Estimator Agent & Pricing Engine
10. **Phase 10**: Writer & Compliance Reviewer Agents
11. **Phase 11**: LangGraph Orchestration, Supervisor, Durable Checkpointing & Human Approval Gates
12. **Phase 12**: Word (`.docx`) Export & Full Streamlit Proposal Workspace UI
13. **Phase 13**: End-to-End Verification, Security Hardening & Render Production Deployment

## 13. Current Implementation Status

- **Active Phase**: Phase 5 (Requirements Analyst & Minimal Deterministic Supervisor) — *Implemented on `feature/phase-5-requirements-analyst`*.
- **Implemented**:
  - **Phase 1**: Repository structure (`src/`), Python 3.12 + `uv` environment, `.env` / `.env.example` + Pydantic Settings, minimal Streamlit bootstrap (`app.py` -> `src/ui/app.py`), `pytest` suite, Ruff config, GitHub Actions CI, and official engineering skills.
  - **Phase 2**: Neon PostgreSQL + `pgvector` (`vector` extension enabled), SQLAlchemy 2.x engine/session lifecycle (`src/database/`), Alembic migration infrastructure (`alembic/`), application tables, official `langgraph-checkpoint-postgres` (`PostgresSaver`) persistence with strict Msgpack deserialization, and `boto3` S3-compatible storage client (`src/storage/`).
  - **Phase 3**: AI provider abstraction (`src/providers/`), Google Gemini adapter (`langchain-google-genai`), Cloudflare Workers AI adapter (`httpx`), central `ProviderRouter` with initial agent assignments, bounded retries, opt-in fallback, and `run_steps` `Decimal` cost tracking with USD 3.00 per-run budget enforcement.
  - **Phase 4**: Reusable file validation (`src/services/file_validation.py`), PDF/DOCX/CSV/XLSX/Markdown extraction & cleaning (`src/services/extraction.py`), heading- and page-aware chunking (`src/services/chunking.py`), `gemini-embedding-001` multilingual embeddings (`src/providers/embeddings.py`), document pipeline with S3 + pgvector + embedding reuse (`src/services/document_pipeline.py`), bilingual retrieval with strict benchmark/tender/archive isolation (`src/services/retrieval.py`), business configuration (`src/services/business_config.py`), and 8-page Streamlit Knowledge Library workspace (`src/ui/pages/`).
- **Not Yet Implemented**: Remaining Phase 5–13 features (six AI agents, LangGraph workflow graph, Langfuse tracing, and `.docx` export).

## 14. Explicit Out-of-Scope Items

- Microservices, Kubernetes, or separate frontend frameworks (React/Next.js).
- Dockerfiles or Docker Compose.
- Premature implementation of Phase 2–13 integrations during Phase 1.
- Autonomous submission of tenders without human approval.

## 15. Important Architectural Decisions and Unresolved Questions

- **Resolved**: Modular monolith in `src/` with `app.py` as a thin Streamlit launcher.
- **Resolved**: Render + Neon + S3 + hosted Langfuse supersedes local storage + Docker Compose.
- **Unresolved (Future Phases)**:
  - Exact Neon PostgreSQL pooling and LangGraph checkpointer schema details (Phase 3 / Phase 11).
  - Exact S3 provider selection (e.g., Cloudflare R2 vs AWS S3) and bucket lifecycle policies (Phase 4).
  - Exact French/English bilingual prompt and embedding model benchmarks (Phase 7 / Phase 8).
