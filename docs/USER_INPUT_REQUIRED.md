# User Input Required

This document tracks every external file, credential, and decision required to complete **live 6-tender acceptance testing** and **Render production deployment**.

---

## Group A: Assets for Live Acceptance Testing

The following **41 reference files** have been copied into the gitignored `data/` directory and validated locally (`validate_uploaded_file`, `pypdf`, `openpyxl`):

| Asset Group | Location | Count | Status |
|---|---|---|---|
| Six Tender PDFs (EN/FR) | `data/tender/` | 6 `.pdf` | **Present & Validated** (`18–37` pages each) |
| Six Benchmark Answer Keys | `data/RFP_Response_Crew_Six_Answer_Keys/` | 6 `.xlsx` | **Present & Validated** (`Must Requirements`, `Trap and QA Checks`, `Read Me`) |
| Six Tech Lead Estimates | `data/RFP_Response_Crew_Six_Tech_Lead_Estimates/` | 6 `.xlsx` | **Present & Validated** (`Role Hours`, `Estimate Summary`, `Rate Card Reference`, `Assumptions and Risks`) |
| Noorisys Case Studies | `data/case_study/` | 8 `.md` | **Present & Validated** |
| Past Noorisys Proposals | `data/Past Noorisys proposals/` | 15 (`.pdf`/`.md`) | **Present & Validated** |

### Still Needed / Verify Before Live Run
1. **Branded Noorisys Proposal `.docx` Template**: Confirm whether the official `.docx` template (with `{{PLACEHOLDER}}` tags) is already uploaded in your Neon/S3 environment, or provide the `.docx` template file to upload via **Business Configuration → Proposal templates**.
2. **Official Rate Card & Estimation Template**: Confirm whether the active Rate Card and Estimation Template in Neon match the `Rate Card Reference` sheet in `data/RFP_Response_Crew_Six_Tech_Lead_Estimates/`.
3. **Live Execution Approval**: Live 6-tender evaluation (`evaluate_phase5_tenders.py --version v3` and `evaluate_e2e_phases_9_11.py --mode live`) requires internet access to Neon/S3/Gemini and explicit approval to incur paid AI calls (estimated `< $0.10` per tender).

---

## Group B: Required for Production Deployment (Render)

Do **not** paste secrets into source code or chat. Configure these in the **Render Dashboard** and **Identity Provider** per [`docs/PRODUCTION_ENVIRONMENT_SETUP.md`](PRODUCTION_ENVIRONMENT_SETUP.md).

1. **Render Account & Service Approval**:
   - Approval to create/deploy the `rfp-response-crew` web service (`standard` plan, 2 GB RAM) from [`render.yaml`](../render.yaml).
2. **Neon Production PostgreSQL**:
   - Dedicated production `DATABASE_URL` (`?sslmode=require`, `pgvector` extension enabled) — separate from any test/dev database.
3. **S3-Compatible Production Bucket**:
   - `S3_ENDPOINT_URL` (`https://...`), `S3_BUCKET_NAME` (private, public access blocked), `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`.
4. **AI Provider Credentials**:
   - `GOOGLE_API_KEY` (Google Gemini primary + `gemini-embedding-001`).
   - `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` (Cloudflare Workers AI secondary).
5. **Langfuse Cloud Credentials**:
   - `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL`.
6. **OIDC Identity Provider & `.streamlit/secrets.toml`**:
   - OIDC `client_id`, `client_secret`, `server_metadata_url`, `cookie_secret`, and registered callback URL `https://<your-render-service>.onrender.com/oauth2callback`.
7. **Production RBAC Identities**:
   - `ADMIN_USERS` (comma-separated admin emails/identities).
   - `EVALUATOR_USERS` (comma-separated evaluator emails/identities).
   - `SECRET_KEY` (64-char random hex).

---

## Group C: Optional or Recoverable Inputs

- **Synthetic test fixtures**: Additional synthetic EN/FR PDFs for non-acceptance CI/regression testing.
- **Demo Video Recording**: Screen recording following [`deliverables/final_writeup/demo_video_plan.md`](../deliverables/final_writeup/demo_video_plan.md) once the live environment is active.
- **Live Langfuse Trace URLs**: Captured automatically once live 6-tender runs execute against Langfuse Cloud.
