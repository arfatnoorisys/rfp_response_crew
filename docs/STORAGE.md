# File Storage Architecture & Setup (`S3-Compatible` + `boto3`)

## 1. Storage Architecture

RFP Response Crew stores binary documents (uploaded tender PDFs, historical proposals, case studies, and generated `.docx` proposals) in private **S3-compatible object storage** using **`boto3`**, keeping PostgreSQL free of large binary payloads.

Implementation lives in `src/storage/`:

- `src/storage/models.py`: `StoredObjectInfo`, `StorageConfigError`, `InvalidStorageKeyError`, `StorageOperationError`.
- `src/storage/s3.py`: `S3Storage` client wrapper, `sanitize_filename()`, `validate_storage_key()`, and canonical key builders.

## 2. Environment Configuration

```dotenv
S3_ENDPOINT_URL=
S3_ACCESS_KEY_ID=
S3_SECRET_ACCESS_KEY=
S3_BUCKET_NAME=
S3_REGION=
```

- Path-style addressing (`addressing_style="path"`) is configured in `src/storage/s3.py` for S3-compatible providers (such as Neon Storage, Cloudflare R2, or MinIO).
- All credentials are loaded via `src/config.py` (`SecretStr`) and never committed to Git or logged.

## 3. Object Key Organisation

| Artifact | Key Pattern | Helper Function |
|---|---|---|
| Uploaded Tender PDF | `tenders/{run_id}/{safe_filename}` | `tender_storage_key(run_id, filename)` |
| Historical Proposal | `proposal-library/{document_id}/{safe_filename}` | `proposal_library_key(document_id, filename)` |
| Case Study | `case-studies/{document_id}/{safe_filename}` | `case_study_key(document_id, filename)` |
| Generated Proposal | `generated-proposals/{run_id}/{version}/{safe_filename}` | `generated_proposal_key(run_id, version, filename)` |

## 4. Usage Example

```python
from src.storage import S3Storage, tender_storage_key

storage = S3Storage()
key = tender_storage_key(run_id="123e4567-e89b-12d3-a456-426614174000", filename="tender.pdf")

info = storage.upload_bytes(key, pdf_bytes, content_type="application/pdf")
if storage.exists(key):
    data = storage.download_bytes(key)
```

## 5. File Security

- **Private Bucket**: Tender documents and proposals must never be publicly accessible; temporary access uses short-lived SigV4 presigned URLs (`generate_presigned_url`).
- **Path Traversal Prevention**: `sanitize_filename()` rejects `/`, `\`, and `..` segments, and `validate_storage_key()` rejects absolute or traversal keys.
- **Generated Keys**: Object keys are always constructed server-side from UUIDs and sanitized filenames.

## 6. Testing

- **Unit tests** (in-memory fake S3 client): `uv run pytest tests/unit/test_storage.py`
- **Live integration test** (skips automatically if `S3_BUCKET_NAME` or credentials are unset): `uv run pytest tests/integration/test_s3_storage.py`
