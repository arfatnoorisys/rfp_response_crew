"""Integration tests for S3-compatible object storage round-trip."""

from uuid import uuid4

import pytest

from src.config import get_settings
from src.storage import S3Storage, tender_storage_key


def _require_s3() -> S3Storage:
    settings = get_settings()
    if (
        not settings.s3_bucket_name
        or settings.s3_access_key_id is None
        or settings.s3_secret_access_key is None
    ):
        pytest.skip("S3 bucket or credentials are not configured for integration tests.")
    storage = S3Storage(settings)
    if not storage.bucket_exists():
        pytest.skip(f"Configured S3 bucket '{storage.bucket_name}' does not exist.")
    return storage


def test_s3_upload_download_and_cleanup_round_trip() -> None:
    """S3Storage performs a live upload, metadata check, download, and cleanup."""
    storage = _require_s3()
    key = tender_storage_key(f"phase2-smoke-{uuid4()}", "smoke-tender.pdf")
    payload = b"%PDF-1.4\n%Phase 2 S3 smoke test\n"

    try:
        uploaded = storage.upload_bytes(key, payload, content_type="application/pdf")
        assert uploaded.key == key
        assert storage.exists(key) is True

        meta = storage.get_metadata(key)
        assert meta.size_bytes == len(payload)
        assert storage.download_bytes(key) == payload
    finally:
        storage.delete(key)
