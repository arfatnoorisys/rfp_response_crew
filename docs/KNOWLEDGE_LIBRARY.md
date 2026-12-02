# Knowledge Library, Document Processing & Business Configuration (Phase 4)

## 1. Setup & Running

1. Apply the Phase 4 Alembic migration (when `DATABASE_URL` is configured):
   ```bash
   uv run alembic upgrade head
   ```
2. Start the Streamlit workspace:
   ```bash
   uv run streamlit run app.py
   ```

## 2. Document Categories & Data Classifications

The **Document upload** page adapts its visible fields to the selected category and assigns internal classification, source type, and approval defaults automatically:

| Category | User-Provided Fields | Auto-Assigned Defaults | Retrieval Eligible? |
|---|---|---|---|
| `case_study` | File(s), Language (`English`/`French`), **Source URL** (required), optional details | `production`, `pending_review`, `noorisys_website` | Yes (when approved & not archived) |
| `proposal` | File(s), Language (`English`/`French`) | `synthetic_test_data`, `pending_review`, `synthetic_example` | Yes (labelled synthetic) |
| `supporting_document` | File(s), Language (`English`/`French`), optional Source URL | `production`, `pending_review`, `supporting_upload` | Yes (when approved) |
| `tender` | PDF file(s), Language (`English`/`French`) | `tender_test_data`, `approved`, `tender_upload` | **No** |
| `answer_key` | File, **Associated tender** (required) | `benchmark_confidential`, `approved`, `benchmark_admin` | **Never** |
| `tech_lead_estimate` | File, **Associated tender** (required) | `benchmark_confidential`, `approved`, `benchmark_admin` | **Never** |

- **Typography & formatting**: Configured in `.streamlit/config.toml` (Source Sans at 14px base, compact padding). Dates display as `DD/MM/YYYY`, and forms set `enter_to_submit=False` to prevent accidental Enter submissions.

## 3. Supported Formats & Validation

- Supported formats: **PDF** (`.pdf`), **Markdown** (`.md`), **Word** (`.docx`), **CSV** (`.csv`), and **Excel** (`.xlsx`, for structured benchmark data).
- Server-side validation checks filename safety (no path traversal), file size (`MAX_UPLOAD_SIZE_MB`, default 50 MB), MIME consistency, magic headers (`%PDF-`, OOXML ZIP structure), and UTF-8 validity.
- Duplicate uploads are rejected via SHA-256 `content_hash`.

## 4. Processing Pipeline & Retrying Failures

`Upload → Validate → SHA-256 Deduplicate → Store in S3 → Save Metadata → Extract Text → Clean Text → Chunk → Embed (gemini-embedding-001, 768 dims) → Store in pgvector`

- **PDF Extraction**: Uses `pypdf` with 1-based physical page numbers. Empty, low-text, and likely scanned/image-only pages are detected and flagged as `needs_review` (OCR is out of scope).
- **Embedding Reuse**: Chunks store `content_hash` and `embedding_fingerprint`. Reprocessing skips embedding API calls for unchanged chunks.
- **Retry**: If embedding fails, the original S3 object and extracted text in `extraction_metadata` are preserved so **Reprocess / Retry** in **Document management** resumes without re-uploading.

## 5. Business Configuration & Benchmark Isolation

- **Rate Cards**: Role, hourly USD rate, active flag, effective date, version. Only one approved version is active per effective date.
- **Estimation Templates**: `Modules × Roles × Hours + Contingency (%)` with deterministic Python cost previews.
- **Proposal Templates**: Versioned fixed-section templates (9 default sections) with optional `.docx`/`.md` upload and preview.
- **Benchmark Isolation**: `RetrievalService.search()` hard-filters `document_type IN ('proposal', 'case_study', 'supporting_document')`, `data_classification IN ('production', 'synthetic_test_data')`, `approval_status != 'archived'`, and `is_latest = True`.

## 6. Known Limitations

- **No OCR**: Scanned/image-only PDF pages are detected and reported for manual review or future OCR integration.
- **HNSW Index**: `library_chunks.embedding` remains dimension-flexible; an HNSW index can be added once production corpus size warrants it.
