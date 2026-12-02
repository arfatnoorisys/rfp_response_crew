"""Server-side validation and hashing for untrusted document uploads."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import PurePosixPath

from src.schemas.knowledge import SupportedFormat
from src.storage.s3 import sanitize_filename

_EXTENSION_TO_FORMAT: dict[str, SupportedFormat] = {
    ".pdf": "pdf",
    ".md": "md",
    ".markdown": "md",
    ".docx": "docx",
    ".csv": "csv",
    ".xlsx": "xlsx",
}

_ALLOWED_MIMES: dict[SupportedFormat, frozenset[str]] = {
    "pdf": frozenset({"application/pdf", "application/x-pdf", "application/octet-stream"}),
    "md": frozenset({"text/markdown", "text/plain", "text/x-markdown", "application/octet-stream"}),
    "docx": frozenset(
        {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/zip",
            "application/octet-stream",
        }
    ),
    "csv": frozenset({"text/csv", "application/csv", "text/plain", "application/octet-stream"}),
    "xlsx": frozenset(
        {
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/zip",
            "application/octet-stream",
        }
    ),
}


class FileValidationError(ValueError):
    """Raised when an uploaded file fails security, size, format, or integrity checks."""


def compute_sha256(data: bytes) -> str:
    """Return the lowercase hex SHA-256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def _validate_zip_ooxml(data: bytes, required_prefix: str, fmt: str) -> None:
    """Verify OOXML ZIP container structure without executing or extracting macros."""
    if not data.startswith(b"PK\x03\x04"):
        raise FileValidationError(f"Uploaded .{fmt} file does not have a valid ZIP/OOXML header.")
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            names = zf.namelist()
    except zipfile.BadZipFile as exc:
        raise FileValidationError(
            f"Uploaded .{fmt} file is corrupted or not a valid archive."
        ) from exc

    if "[Content_Types].xml" not in names or not any(
        name.startswith(required_prefix) for name in names
    ):
        raise FileValidationError(
            f"Uploaded .{fmt} file is missing required Office Open XML structure."
        )


def validate_uploaded_file(
    filename: str,
    data: bytes,
    *,
    max_size_mb: int = 50,
    mime_type: str | None = None,
    allowed_formats: frozenset[SupportedFormat] | None = None,
) -> tuple[str, SupportedFormat, str]:
    """Validate an uploaded file's name, size, extension, MIME, and binary signature.

    Returns (safe_filename, normalized_format, sha256_hex).
    """
    safe_name = sanitize_filename(filename)
    ext = PurePosixPath(safe_name).suffix.lower()
    fmt = _EXTENSION_TO_FORMAT.get(ext)
    if fmt is None:
        raise FileValidationError(
            f"Unsupported file extension '{ext}'. Allowed: pdf, md, docx, csv, xlsx."
        )
    if allowed_formats is not None and fmt not in allowed_formats:
        allowed_str = ", ".join(sorted(allowed_formats))
        raise FileValidationError(
            f"File format '.{fmt}' is not allowed for this workflow (allowed: {allowed_str})."
        )

    if not data:
        raise FileValidationError("Uploaded file is empty (0 bytes).")
    max_bytes = max_size_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise FileValidationError(f"Uploaded file exceeds the {max_size_mb} MB size limit.")

    if mime_type:
        normalized_mime = mime_type.split(";", 1)[0].strip().lower()
        if normalized_mime and normalized_mime not in _ALLOWED_MIMES[fmt]:
            raise FileValidationError(
                f"MIME type '{normalized_mime}' does not match '.{fmt}' file format."
            )

    if fmt == "pdf":
        if b"%PDF-" not in data[:1024]:
            raise FileValidationError("Uploaded PDF does not contain a valid %PDF- header.")
    elif fmt == "docx":
        _validate_zip_ooxml(data, "word/", "docx")
    elif fmt == "xlsx":
        _validate_zip_ooxml(data, "xl/", "xlsx")
    elif fmt in {"md", "csv"}:
        if b"\x00" in data:
            raise FileValidationError(f"Uploaded .{fmt} file contains binary null bytes.")
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise FileValidationError(f"Uploaded .{fmt} file must be valid UTF-8 text.") from exc

    return safe_name, fmt, compute_sha256(data)
