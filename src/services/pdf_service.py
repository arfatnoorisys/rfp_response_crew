"""Tender-focused PDF loading, validation, page-aware extraction, and safeguard checks."""

from __future__ import annotations

import io
from typing import Any

from pydantic import BaseModel, Field
from pypdf import PdfReader

from src.schemas.knowledge import ExtractedPage, ExtractionResult
from src.services.extraction import ExtractionError, extract_pdf
from src.services.file_validation import FileValidationError, validate_uploaded_file
from src.storage.s3 import S3Storage


class PDFExtractionError(ExtractionError):
    """Base error for tender PDF validation and extraction failures."""


class EncryptedPDFError(PDFExtractionError):
    """Raised when an uploaded tender PDF is encrypted or password-protected."""


class ScannedPDFUnsupportedError(PDFExtractionError):
    """Raised when a tender PDF appears to be scanned/image-only (OCR out of scope)."""

    def __init__(self, message: str, *, extraction: TenderPDFExtraction | None = None) -> None:
        super().__init__(message)
        self.extraction = extraction


class TenderPDFExtraction(BaseModel):
    """Validated page-by-page tender PDF extraction preserving 1-based physical page numbers."""

    document_id: str
    filename: str
    sha256: str
    total_pages: int = Field(ge=0)
    pages: list[ExtractedPage] = Field(default_factory=list)
    page_labels: dict[int, str] = Field(default_factory=dict)
    empty_pages: list[int] = Field(default_factory=list)
    low_text_pages: list[int] = Field(default_factory=list)
    likely_scanned_pages: list[int] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    needs_manual_review: bool = False
    is_scanned_only: bool = False

    def non_empty_pages(self) -> list[ExtractedPage]:
        """Return pages with non-empty extracted text in ascending page order."""
        return [p for p in self.pages if p.text.strip()]

    def to_metadata_dict(self) -> dict[str, Any]:
        """Return safe, non-sensitive extraction metadata for persistence and tracing."""
        return {
            "document_id": self.document_id,
            "filename": self.filename,
            "sha256": self.sha256,
            "total_pages": self.total_pages,
            "non_empty_page_count": len(self.non_empty_pages()),
            "empty_pages": list(self.empty_pages),
            "low_text_pages": list(self.low_text_pages),
            "likely_scanned_pages": list(self.likely_scanned_pages),
            "has_printed_page_labels": bool(self.page_labels),
            "needs_manual_review": self.needs_manual_review,
            "is_scanned_only": self.is_scanned_only,
            "warning_count": len(self.warnings),
        }


def _extract_printed_page_labels(reader: PdfReader) -> dict[int, str]:
    """Read optional PDF page labels separately from authoritative 1-based page indices."""
    try:
        raw_labels = getattr(reader, "page_labels", None)
    except Exception:
        return {}
    if not isinstance(raw_labels, (list, tuple)):
        return {}
    labels: dict[int, str] = {}
    for idx, label in enumerate(raw_labels, start=1):
        if label is not None and str(label).strip():
            labels[idx] = str(label).strip()
    return labels


def extract_tender_pdf_bytes(
    data: bytes,
    *,
    document_id: str,
    filename: str = "tender.pdf",
    max_size_mb: int = 50,
    raise_on_scanned: bool = True,
) -> TenderPDFExtraction:
    """Validate and extract a tender PDF byte payload page-by-page using pypdf."""
    try:
        safe_name, _, sha256 = validate_uploaded_file(
            filename,
            data,
            max_size_mb=max_size_mb,
            allowed_formats=frozenset({"pdf"}),
        )
    except FileValidationError as exc:
        raise PDFExtractionError(f"Invalid tender PDF '{filename}': {exc}") from exc

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise PDFExtractionError(f"Malformed tender PDF '{safe_name}': {exc}") from exc

    if reader.is_encrypted:
        raise EncryptedPDFError(
            f"Tender PDF '{safe_name}' is encrypted/password-protected and cannot be processed."
        )

    page_labels = _extract_printed_page_labels(reader)
    base_result: ExtractionResult = extract_pdf(document_id, data)

    if base_result.total_pages == 0:
        raise PDFExtractionError(f"Tender PDF '{safe_name}' has 0 pages.")

    non_empty_ok = [p for p in base_result.pages if p.status == "ok"]
    is_scanned_only = bool(base_result.likely_scanned_pages) and not non_empty_ok

    extraction = TenderPDFExtraction(
        document_id=document_id,
        filename=safe_name,
        sha256=sha256,
        total_pages=base_result.total_pages,
        pages=base_result.pages,
        page_labels=page_labels,
        empty_pages=base_result.empty_pages,
        low_text_pages=base_result.low_text_pages,
        likely_scanned_pages=base_result.likely_scanned_pages,
        warnings=base_result.warnings,
        needs_manual_review=base_result.needs_manual_review,
        is_scanned_only=is_scanned_only,
    )

    if is_scanned_only and raise_on_scanned:
        raise ScannedPDFUnsupportedError(
            f"Tender PDF '{safe_name}' appears to be scanned/image-only; OCR is not supported.",
            extraction=extraction,
        )

    if not extraction.non_empty_pages():
        raise PDFExtractionError(
            f"Tender PDF '{safe_name}' contains no extractable text across "
            f"{base_result.total_pages} pages."
        )

    return extraction


def load_and_extract_tender_pdf(
    storage: S3Storage,
    *,
    document_id: str,
    storage_key: str,
    filename: str = "tender.pdf",
    max_size_mb: int = 50,
    raise_on_scanned: bool = True,
) -> TenderPDFExtraction:
    """Load a tender PDF from S3-compatible storage and extract it page-by-page."""
    data = storage.download_bytes(storage_key, max_bytes=max_size_mb * 1024 * 1024)
    return extract_tender_pdf_bytes(
        data,
        document_id=document_id,
        filename=filename,
        max_size_mb=max_size_mb,
        raise_on_scanned=raise_on_scanned,
    )
