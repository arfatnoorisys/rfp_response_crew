"""Unit tests for S3 storage key safety and client operations."""

import io
from datetime import UTC, datetime
from typing import Any

import pytest
from botocore.exceptions import ClientError

from src.config import Settings
from src.storage import (
    InvalidStorageKeyError,
    S3Storage,
    StorageConfigError,
    StorageOperationError,
    case_study_key,
    generated_proposal_key,
    proposal_library_key,
    sanitize_filename,
    tender_storage_key,
    validate_storage_key,
)


class _FakeS3Client:
    """Minimal in-memory S3 client fake for unit testing S3Storage."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        bucket = kwargs["Bucket"]
        key = kwargs["Key"]
        body = kwargs["Body"]
        self.objects[(bucket, key)] = {
            "Body": body,
            "ContentType": kwargs.get("ContentType"),
            "Metadata": kwargs.get("Metadata", {}),
            "ETag": '"fake-etag-123"',
            "LastModified": datetime.now(UTC),
        }
        return {"ETag": '"fake-etag-123"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        obj = self.objects.get((Bucket, Key))
        if obj is None:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "Not found"}},
                "GetObject",
            )
        return {"Body": io.BytesIO(obj["Body"])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        obj = self.objects.get((Bucket, Key))
        if obj is None:
            raise ClientError(
                {"Error": {"Code": "404", "Message": "Not Found"}},
                "HeadObject",
            )
        return {
            "ContentLength": len(obj["Body"]),
            "ContentType": obj["ContentType"],
            "ETag": obj["ETag"],
            "LastModified": obj["LastModified"],
            "Metadata": obj["Metadata"],
        }

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop((Bucket, Key), None)
        return {}

    def generate_presigned_url(
        self,
        *,
        ClientMethod: str,
        Params: dict[str, Any],
        ExpiresIn: int,
    ) -> str:
        return (
            f"https://storage.example/{Params['Bucket']}/{Params['Key']}"
            f"?method={ClientMethod}&expires={ExpiresIn}"
        )


def test_sanitize_filename_and_key_builders() -> None:
    """Canonical storage keys sanitize filenames and match the required hierarchy."""
    assert sanitize_filename("RFP Tender (2026).pdf") == "RFP_Tender_2026_.pdf"
    assert tender_storage_key("run-1", "my tender.pdf") == "tenders/run-1/my_tender.pdf"
    assert proposal_library_key("doc-1", "prev.pdf") == "proposal-library/doc-1/prev.pdf"
    assert case_study_key("doc-2", "case.docx") == "case-studies/doc-2/case.docx"
    assert (
        generated_proposal_key("run-1", 2, "proposal.docx")
        == "generated-proposals/run-1/2/proposal.docx"
    )


@pytest.mark.parametrize(
    "bad_name",
    ["", "   ", "../secret.pdf", "a/b.pdf", r"a\b.pdf", "..", "...."],
)
def test_sanitize_filename_rejects_traversal(bad_name: str) -> None:
    """Path separators and traversal sequences are rejected."""
    with pytest.raises(InvalidStorageKeyError):
        sanitize_filename(bad_name)


@pytest.mark.parametrize(
    "bad_key",
    ["", "/absolute/key.pdf", "tenders/../secret.pdf", r"tenders\key.pdf"],
)
def test_validate_storage_key_rejects_unsafe_keys(bad_key: str) -> None:
    """Unsafe object keys are rejected."""
    with pytest.raises(InvalidStorageKeyError):
        validate_storage_key(bad_key)


def test_s3_storage_requires_bucket_and_credentials(default_settings: Settings) -> None:
    """S3Storage fails clearly when bucket or credentials are missing."""
    with pytest.raises(StorageConfigError):
        S3Storage(default_settings)

    with pytest.raises(StorageConfigError):
        S3Storage(default_settings, bucket_name="uploads")


def test_s3_storage_round_trip_with_fake_client(default_settings: Settings) -> None:
    """S3Storage uploads, checks existence, reads metadata, downloads, presigns, and deletes."""
    storage = S3Storage(default_settings, client=_FakeS3Client(), bucket_name="test-bucket")
    key = tender_storage_key("run-42", "tender.pdf")
    payload = b"%PDF-1.4 fake content"

    info = storage.upload_bytes(
        key,
        payload,
        content_type="application/pdf",
        metadata={"run_id": "run-42"},
    )
    assert info.key == key
    assert info.bucket == "test-bucket"
    assert info.size_bytes == len(payload)
    assert info.etag == "fake-etag-123"

    assert storage.exists(key) is True
    assert storage.download_bytes(key) == payload

    head = storage.get_metadata(key)
    assert head.size_bytes == len(payload)
    assert head.content_type == "application/pdf"
    assert head.metadata == {"run_id": "run-42"}

    url = storage.generate_presigned_url(key, expires_in=600)
    assert "test-bucket" in url and key in url

    storage.delete(key)
    assert storage.exists(key) is False

    with pytest.raises(StorageOperationError):
        storage.download_bytes(key)
