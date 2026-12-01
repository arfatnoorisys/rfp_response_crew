"""S3-compatible file storage exports."""

from src.storage.models import (
    InvalidStorageKeyError,
    StorageConfigError,
    StorageOperationError,
    StoredObjectInfo,
)
from src.storage.s3 import (
    S3Storage,
    case_study_key,
    generated_proposal_key,
    proposal_library_key,
    sanitize_filename,
    tender_storage_key,
    validate_storage_key,
)

__all__ = [
    "InvalidStorageKeyError",
    "S3Storage",
    "StorageConfigError",
    "StorageOperationError",
    "StoredObjectInfo",
    "case_study_key",
    "generated_proposal_key",
    "proposal_library_key",
    "sanitize_filename",
    "tender_storage_key",
    "validate_storage_key",
]
