# Production Environment Setup Guide

This guide documents all configuration required to deploy **RFP Response Crew** to **Render** with **Neon PostgreSQL (`pgvector`)**, **S3-compatible storage**, **Google Gemini**, **Cloudflare Workers AI**, **Langfuse**, and **Streamlit OIDC**.

---

## 1. Minimum Render Service Configuration

- **Blueprint**: [`render.yaml`](../render.yaml)
- **Plan**: `standard` (2 GB RAM, dedicated CPU, **no auto-sleep**).
  - *Why not Render Free?* Free instances spin down after 15 minutes of inactivity, lose in-memory Streamlit sessions during long-running LangGraph workflows, and have insufficient memory (512 MB) for concurrent PDF parsing, `pypdf` extraction, and `python-docx` generation.
- **Python**: `3.12` (`.python-version`)
- **Build Command**: `pip install --no-cache-dir uv && uv sync --frozen --no-dev`
- **Pre-Deploy Command**: `uv run alembic upgrade head`
- **Start Command**: `uv run streamlit run app.py --server.port $PORT --server.address 0.0.0.0 --server.headless true --browser.gatherUsageStats false`
- **Health Check Path**: `/_stcore/health`
- **Persistent State**: Render local disk is ephemeral. All files live in **S3-compatible storage** and all application/checkpoint state lives in **Neon PostgreSQL**.

---

## 2. Environment Variables Reference

Configure these in the **Render Dashboard → Environment** (never commit secrets to Git).

| Variable | Required | Default | How to Obtain / Configure |
|---|---|---|---|
| `APP_NAME` | No | `RFP Response Crew` | Application display name |
| `APP_ENV` | **Yes** | `production` | Must be `production` or `staging` to enforce fail-closed OIDC & RBAC |
| `APP_DEBUG` | **Yes** | `false` | Must be `false` in production |
| `APP_LOG_LEVEL` | No | `INFO` | `INFO` or `WARNING` in production |
| `MAX_RUN_BUDGET_USD` | No | `3.00` | Maximum AI spend per tender run (USD) |
| `MAX_RUN_STEPS` | No | `40` | Maximum agent steps per tender run |
| `MAX_UPLOAD_SIZE_MB` | No | `50` | Maximum upload/download size cap (MB) |
| `EMBEDDING_MODEL` | No | `gemini-embedding-001` | Google Gemini multilingual embedding model |
| `EMBEDDING_DIMENSIONS` | No | `768` | Vector dimensions (`pgvector` column width) |
| `CHUNK_SIZE_CHARS` | No | `1200` | Knowledge library chunk size |
| `CHUNK_OVERLAP_CHARS` | No | `200` | Knowledge library chunk overlap |
| `DATABASE_URL` | **Yes** | — | Neon PostgreSQL pooled connection string with `?sslmode=require` |
| `GOOGLE_API_KEY` | **Yes** | — | Google AI Studio / Gemini API key |
| `CLOUDFLARE_API_TOKEN` | Recommended | — | Cloudflare Workers AI token (secondary provider) |
| `CLOUDFLARE_ACCOUNT_ID` | Recommended | — | Cloudflare account ID |
| `S3_ENDPOINT_URL` | **Yes** (R2/custom) | — | Must use `https://` in production (e.g., Cloudflare R2 endpoint) |
| `S3_ACCESS_KEY_ID` | **Yes** | — | S3/R2 IAM access key (least-privilege bucket read/write) |
| `S3_SECRET_ACCESS_KEY` | **Yes** | — | S3/R2 IAM secret key |
| `S3_BUCKET_NAME` | **Yes** | — | Dedicated private bucket (public access **disabled**) |
| `S3_REGION` | **Yes** | — | Bucket region (e.g., `auto` for R2, `eu-west-1` for AWS S3) |
| `LANGFUSE_PUBLIC_KEY` | Recommended | — | Langfuse Cloud project public key (`pk-lf-...`) |
| `LANGFUSE_SECRET_KEY` | Recommended | — | Langfuse Cloud project secret key (`sk-lf-...`) |
| `LANGFUSE_BASE_URL` | Recommended | — | Langfuse Cloud URL (e.g., `https://cloud.langfuse.com`) |
| `SECRET_KEY` | **Yes** | — | 64-char random hex secret for app/session signing |
| `ADMIN_USERS` | **Yes** | — | Comma-separated emails/identities for `admin` role |
| `EVALUATOR_USERS` | Optional | — | Comma-separated emails/identities for `evaluator` role |
| `OIDC_ROLE_CLAIM` | No | `roles` | OIDC token claim carrying `admin` / `evaluator` / `user` roles |

---

## 3. Streamlit OIDC Authentication (`.streamlit/secrets.toml`)

In Render, mount `.streamlit/secrets.toml` as a **Secret File** (path: `/opt/render/project/src/.streamlit/secrets.toml`):

```toml
[auth]
redirect_uri = "https://<your-render-service>.onrender.com/oauth2callback"
cookie_secret = "<generate-random-64-char-secret>"
client_id = "<oidc-client-id>"
client_secret = "<oidc-client-secret>"
server_metadata_url = "https://<your-idp>/.well-known/openid-configuration"
```

- **Callback URL**: Register `https://<your-render-service>.onrender.com/oauth2callback` in your Identity Provider (Google Workspace, Auth0, Okta, or Microsoft Entra ID).
- **Fail-Closed Behaviour**: When `APP_ENV=production`, unauthenticated users are blocked via `st.stop()` and prompted to sign in. Role checks fail closed if neither `ADMIN_USERS`/`EVALUATOR_USERS` nor OIDC role claims are configured.

---

## 4. Database & Storage Readiness Checklist

1. **Neon PostgreSQL**:
   - Enable `pgvector` extension (`CREATE EXTENSION IF NOT EXISTS vector;`).
   - Use `?sslmode=require` in `DATABASE_URL`.
   - Run `uv run alembic upgrade head` (configured as `preDeployCommand` in `render.yaml`).
   - LangGraph checkpoint tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) are initialized automatically via `PostgresSaver.setup()` and must **never** be managed by Alembic.
2. **S3-Compatible Bucket**:
   - Block all public access (`BlockPublicAcls`, `IgnorePublicAcls`, `BlockPublicPolicy`, `RestrictPublicBuckets`).
   - All downloads are streamed server-side via `S3Storage.download_bytes(..., max_bytes=...)` after RBAC and ownership verification.
