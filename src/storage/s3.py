"""S3-compatible object storage client and safe key helpers."""

import re
from pathlib import PurePosixPath
from typing import Any, Literal
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from src.config import Settings, get_settings
from src.storage.models import (
    InvalidStorageKeyError,
    StorageConfigError,
    StorageOperationError,
    StoredObjectInfo,
)

_SAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename(filename: str) -> str:
    """Validate and normalize a user-supplied filename to a safe basename."""
    raw = filename.strip()
    if not raw:
        raise InvalidStorageKeyError("Filename must not be empty.")
    if "/" in raw or "\\" in raw:
        raise InvalidStorageKeyError("Filename must not contain path separators.")
    if raw in {".", ".."} or ".." in raw:
        raise InvalidStorageKeyError("Filename must not contain traversal sequences.")

    cleaned = _SAFE_FILENAME_CHARS.sub("_", raw).strip("._")
    if not cleaned:
        raise InvalidStorageKeyError("Filename contains no valid characters.")
    return cleaned


def validate_storage_key(key: str) -> str:
    """Validate a generated S3 object key against traversal and formatting errors."""
    cleaned = key.strip()
    if not cleaned:
        raise InvalidStorageKeyError("Storage key must not be empty.")
    if cleaned.startswith("/") or "\\" in cleaned:
        raise InvalidStorageKeyError("Storage key must be a relative POSIX key.")
    parts = PurePosixPath(cleaned).parts
    if any(part in {".", ".."} for part in parts):
        raise InvalidStorageKeyError("Storage key must not contain traversal segments.")
    return cleaned


def tender_storage_key(run_id: UUID | str, filename: str = "original-tender.pdf") -> str:
    """Build the canonical object key for an uploaded tender PDF."""
    return validate_storage_key(f"tenders/{run_id}/{sanitize_filename(filename)}")


def proposal_library_key(document_id: UUID | str, filename: str) -> str:
    """Build the canonical object key for a historical proposal document."""
    return validate_storage_key(f"proposal-library/{document_id}/{sanitize_filename(filename)}")


def case_study_key(document_id: UUID | str, filename: str) -> str:
    """Build the canonical object key for a case study document."""
    return validate_storage_key(f"case-studies/{document_id}/{sanitize_filename(filename)}")


def generated_proposal_key(
    run_id: UUID | str,
    version: int,
    filename: str = "proposal.docx",
) -> str:
    """Build the canonical object key for a generated DOCX proposal."""
    if version < 1:
        raise InvalidStorageKeyError("Proposal version must be >= 1.")
    return validate_storage_key(
        f"generated-proposals/{run_id}/{version}/{sanitize_filename(filename)}"
    )


def tender_document_key(
    tender_id: UUID | str,
    filename: str = "original.pdf",
    *,
    version: int = 1,
) -> str:
    """Build the Phase 4 object key for an uploaded tender PDF."""
    if version < 1:
        raise InvalidStorageKeyError("Version must be >= 1.")
    safe_name = sanitize_filename(filename)
    if version == 1:
        return validate_storage_key(f"tenders/{tender_id}/{safe_name}")
    return validate_storage_key(f"tenders/{tender_id}/v{version}/{safe_name}")


def library_proposal_key(
    document_id: UUID | str,
    filename: str,
    *,
    is_synthetic: bool = False,
    version: int = 1,
) -> str:
    """Build the Phase 4 object key for production or synthetic proposal examples."""
    if version < 1:
        raise InvalidStorageKeyError("Version must be >= 1.")
    tier = "synthetic" if is_synthetic else "production"
    return validate_storage_key(
        f"proposal-library/{tier}/{document_id}/v{version}/{sanitize_filename(filename)}"
    )


def noorisys_case_study_key(
    document_id: UUID | str,
    filename: str,
    *,
    version: int = 1,
) -> str:
    """Build the Phase 4 object key for Noorisys public case studies."""
    if version < 1:
        raise InvalidStorageKeyError("Version must be >= 1.")
    return validate_storage_key(
        f"case-studies/noorisys-public/{document_id}/v{version}/{sanitize_filename(filename)}"
    )


def supporting_document_key(
    document_id: UUID | str,
    filename: str,
    *,
    classification: str = "production",
    version: int = 1,
) -> str:
    """Build the Phase 4 object key for supporting library documents."""
    if version < 1:
        raise InvalidStorageKeyError("Version must be >= 1.")
    return validate_storage_key(
        f"supporting-documents/{sanitize_filename(classification)}/{document_id}/v{version}/{sanitize_filename(filename)}"
    )


def business_data_key(
    kind: Literal["rate-cards", "estimation-templates", "proposal-templates"],
    version: int,
    filename: str,
) -> str:
    """Build the Phase 4 object key for versioned business configuration artifacts."""
    if version < 1:
        raise InvalidStorageKeyError("Version must be >= 1.")
    return validate_storage_key(f"business-data/{kind}/v{version}/{sanitize_filename(filename)}")


def benchmark_key(
    kind: Literal["answer-keys", "tech-lead-estimates"],
    document_id: UUID | str,
    filename: str,
    *,
    version: int = 1,
) -> str:
    """Build the Phase 4 object key for confidential benchmark evaluation files."""
    if version < 1:
        raise InvalidStorageKeyError("Version must be >= 1.")
    return validate_storage_key(
        f"validation/{kind}/{document_id}/v{version}/{sanitize_filename(filename)}"
    )


def _create_boto3_s3_client(settings: Settings) -> Any:
    """Create a configured boto3 S3 client from application settings."""
    if not settings.s3_access_key_id or not settings.s3_secret_access_key:
        raise StorageConfigError("Missing required S3 access credentials.")
    endpoint = settings.s3_endpoint_url.strip() if settings.s3_endpoint_url else None
    if settings.is_production and endpoint and not endpoint.lower().startswith("https://"):
        raise StorageConfigError("S3_ENDPOINT_URL must use https:// in production.")

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.s3_access_key_id.get_secret_value(),
        aws_secret_access_key=settings.s3_secret_access_key.get_secret_value(),
        region_name=settings.s3_region or None,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
        ),
    )


def _format_boto_error(exc: Exception) -> str:
    """Extract a safe, concise error code/message from boto3 exceptions without secrets."""
    if isinstance(exc, ClientError):
        err = exc.response.get("Error", {})
        code = err.get("Code", "ClientError")
        msg = err.get("Message", "")
        return f"{code}: {msg}".strip(": ")
    return str(exc) or type(exc).__name__


class S3Storage:
    """Thin, typed wrapper around boto3 S3-compatible object operations."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: Any = None,
        bucket_name: str | None = None,
    ) -> None:
        active_settings = settings or get_settings()
        resolved_bucket = (bucket_name or active_settings.s3_bucket_name or "").strip()
        if not resolved_bucket:
            raise StorageConfigError("Missing required S3_BUCKET_NAME configuration.")

        self._bucket_name = resolved_bucket
        self._client = client if client is not None else _create_boto3_s3_client(active_settings)

    @property
    def bucket_name(self) -> str:
        """Return the configured S3 bucket name."""
        return self._bucket_name

    def bucket_exists(self) -> bool:
        """Return True if the configured bucket exists and is accessible."""
        try:
            self._client.head_bucket(Bucket=self._bucket_name)
            return True
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"404", "NoSuchBucket", "NotFound"}:
                return False
            raise StorageOperationError(f"Failed to check bucket '{self._bucket_name}'.") from exc
        except BotoCoreError as exc:
            raise StorageOperationError(f"Failed to check bucket '{self._bucket_name}'.") from exc

    def upload_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> StoredObjectInfo:
        """Upload raw bytes to the configured bucket under a validated object key."""
        safe_key = validate_storage_key(key)
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket_name,
            "Key": safe_key,
            "Body": data,
        }
        if content_type:
            kwargs["ContentType"] = content_type
        if metadata:
            kwargs["Metadata"] = metadata

        try:
            response = self._client.put_object(**kwargs)
        except (ClientError, BotoCoreError) as exc:
            raise StorageOperationError(
                f"Failed to upload object '{safe_key}': {_format_boto_error(exc)}"
            ) from exc

        etag = response.get("ETag")
        return StoredObjectInfo(
            key=safe_key,
            bucket=self._bucket_name,
            size_bytes=len(data),
            content_type=content_type,
            etag=etag.strip('"') if isinstance(etag, str) else None,
            metadata=metadata or {},
        )

    def download_bytes(self, key: str, *, max_bytes: int | None = None) -> bytes:
        """Download an object's byte contents, optionally enforcing ContentLength & stream caps."""
        safe_key = validate_storage_key(key)
        try:
            if max_bytes is not None:
                head = self._client.head_object(Bucket=self._bucket_name, Key=safe_key)
                content_length = head.get("ContentLength")
                if isinstance(content_length, int) and content_length > max_bytes:
                    raise StorageOperationError(
                        f"Object '{safe_key}' exceeds maximum allowed size ({max_bytes} bytes)."
                    )
            response = self._client.get_object(Bucket=self._bucket_name, Key=safe_key)
            body = response["Body"]
            if max_bytes is None:
                return body.read()
            data = body.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise StorageOperationError(
                    f"Object '{safe_key}' exceeded maximum allowed size ({max_bytes} bytes)."
                )
            return data
        except StorageOperationError:
            raise
        except (ClientError, BotoCoreError) as exc:
            raise StorageOperationError(
                f"Failed to download object '{safe_key}': {_format_boto_error(exc)}"
            ) from exc

    def exists(self, key: str) -> bool:
        """Return True if the object exists in the bucket."""
        safe_key = validate_storage_key(key)
        try:
            self._client.head_object(Bucket=self._bucket_name, Key=safe_key)
            return True
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise StorageOperationError(f"Failed to check object '{safe_key}'.") from exc
        except BotoCoreError as exc:
            raise StorageOperationError(f"Failed to check object '{safe_key}'.") from exc

    def get_metadata(self, key: str) -> StoredObjectInfo:
        """Retrieve object metadata via HeadObject."""
        safe_key = validate_storage_key(key)
        try:
            response = self._client.head_object(Bucket=self._bucket_name, Key=safe_key)
        except (ClientError, BotoCoreError) as exc:
            raise StorageOperationError(f"Failed to read metadata for '{safe_key}'.") from exc

        etag = response.get("ETag")
        return StoredObjectInfo(
            key=safe_key,
            bucket=self._bucket_name,
            size_bytes=response.get("ContentLength"),
            content_type=response.get("ContentType"),
            etag=etag.strip('"') if isinstance(etag, str) else None,
            last_modified=response.get("LastModified"),
            metadata=response.get("Metadata", {}),
        )

    def delete(self, key: str) -> None:
        """Delete an object from the bucket."""
        safe_key = validate_storage_key(key)
        try:
            self._client.delete_object(Bucket=self._bucket_name, Key=safe_key)
        except (ClientError, BotoCoreError) as exc:
            raise StorageOperationError(f"Failed to delete object '{safe_key}'.") from exc

    def generate_presigned_url(
        self,
        key: str,
        *,
        expires_in: int = 3600,
        method: Literal["get_object", "put_object"] = "get_object",
    ) -> str:
        """Generate a short-lived presigned URL for private object access."""
        safe_key = validate_storage_key(key)
        if expires_in < 1:
            raise ValueError("expires_in must be >= 1 second.")
        try:
            return self._client.generate_presigned_url(
                ClientMethod=method,
                Params={"Bucket": self._bucket_name, "Key": safe_key},
                ExpiresIn=expires_in,
            )
        except (ClientError, BotoCoreError) as exc:
            raise StorageOperationError(
                f"Failed to generate presigned URL for '{safe_key}'."
            ) from exc
