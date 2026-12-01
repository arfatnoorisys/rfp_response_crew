"""Typed storage models and exceptions."""

from datetime import datetime

from pydantic import BaseModel, Field


class StorageConfigError(ValueError):
    """Raised when required S3 storage configuration is missing."""


class InvalidStorageKeyError(ValueError):
    """Raised when a filename or object key fails safety validation."""


class StorageOperationError(RuntimeError):
    """Raised when an S3 object operation fails."""


class StoredObjectInfo(BaseModel):
    """Metadata describing an object stored in S3-compatible storage."""

    key: str
    bucket: str
    size_bytes: int | None = None
    content_type: str | None = None
    etag: str | None = None
    last_modified: datetime | None = None
    metadata: dict[str, str] = Field(default_factory=dict)
