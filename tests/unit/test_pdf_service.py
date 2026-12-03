"""Unit tests for tender PDF loading, validation, page-number preservation, and safeguards."""

from __future__ import annotations

import io
from unittest.mock import MagicMock, patch

import pytest
from pypdf import PdfWriter

from src.services.pdf_service import (
    EncryptedPDFError,
    PDFExtractionError,
    ScannedPDFUnsupportedError,
    extract_tender_pdf_bytes,
    load_and_extract_tender_pdf,
)


def _blank_pdf_bytes(num_pages: int = 2) -> bytes:
    writer = PdfWriter()
    for _ in range(num_pages):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _mock_reader(page_specs: list[tuple[str, bool]], *, encrypted: bool = False, labels=None):
    mock_pages = []
    for text, has_images in page_specs:
        page = MagicMock()
        page.extract_text.return_value = text
        page.images = [MagicMock()] if has_images else []
        mock_pages.append(page)
    reader = MagicMock()
    reader.is_encrypted = encrypted
    reader.pages = mock_pages
    reader.page_labels = labels or []
    return reader


def test_extract_multipage_and_annex_preserves_1_based_pages() -> None:
    """Normal multi-page PDF with annex preserves 1-based physical page numbers and labels."""
    valid_pdf = _blank_pdf_bytes(3)
    reader = _mock_reader(
        [
            (
                "Section 1: Overview\nThe vendor must provide 24/7 support across all regions.",
                False,
            ),
            ("", False),  # empty page 2
            ("Annex C: Security\nThe system must encrypt all data at rest using AES-256.", False),
        ],
        labels=["i", "ii", "C-1"],
    )

    with (
        patch("src.services.pdf_service.PdfReader", return_value=reader),
        patch("src.services.extraction.PdfReader", return_value=reader),
    ):
        result = extract_tender_pdf_bytes(valid_pdf, document_id="tender-1", filename="rfp.pdf")

    assert result.document_id == "tender-1"
    assert result.filename == "rfp.pdf"
    assert result.total_pages == 3
    assert [p.page_number for p in result.pages] == [1, 2, 3]
    assert result.empty_pages == [2]
    assert "Annex C" in result.pages[2].text
    assert result.page_labels == {1: "i", 2: "ii", 3: "C-1"}
    assert any("Page 2" in w for w in result.warnings)
    assert result.is_scanned_only is False


def test_extract_rejects_encrypted_pdf() -> None:
    """Encrypted PDFs fail with EncryptedPDFError."""
    valid_pdf = _blank_pdf_bytes(1)
    reader = _mock_reader([("", False)], encrypted=True)
    with patch("src.services.pdf_service.PdfReader", return_value=reader):
        with pytest.raises(EncryptedPDFError, match="encrypted"):
            extract_tender_pdf_bytes(valid_pdf, document_id="t-enc", filename="locked.pdf")


def test_extract_rejects_scanned_only_pdf() -> None:
    """Image-only scanned PDFs raise ScannedPDFUnsupportedError."""
    valid_pdf = _blank_pdf_bytes(2)
    reader = _mock_reader([("", True), ("", True)])
    with (
        patch("src.services.pdf_service.PdfReader", return_value=reader),
        patch("src.services.extraction.PdfReader", return_value=reader),
    ):
        with pytest.raises(ScannedPDFUnsupportedError, match="OCR is not supported") as exc_info:
            extract_tender_pdf_bytes(valid_pdf, document_id="t-scan", filename="scan.pdf")
    assert exc_info.value.extraction is not None
    assert exc_info.value.extraction.is_scanned_only is True
    assert exc_info.value.extraction.likely_scanned_pages == [1, 2]


def test_extract_rejects_malformed_or_non_pdf() -> None:
    """Non-PDF bytes or malformed PDFs raise PDFExtractionError clearly."""
    with pytest.raises(PDFExtractionError, match="Invalid tender PDF"):
        extract_tender_pdf_bytes(b"not a pdf", document_id="t-bad", filename="bad.pdf")

    with patch("src.services.pdf_service.PdfReader", side_effect=ValueError("corrupt xref")):
        with pytest.raises(PDFExtractionError, match="Malformed tender PDF"):
            extract_tender_pdf_bytes(b"%PDF-1.7\ncorrupt", document_id="t-bad", filename="bad.pdf")


def test_load_and_extract_tender_pdf_uses_storage_client() -> None:
    """load_and_extract_tender_pdf downloads from S3StorageClient and extracts pages."""
    valid_pdf = _blank_pdf_bytes(1)
    reader = _mock_reader([("The bidder must submit a signed compliance declaration.", False)])
    storage = MagicMock()
    storage.download_bytes.return_value = valid_pdf

    with (
        patch("src.services.pdf_service.PdfReader", return_value=reader),
        patch("src.services.extraction.PdfReader", return_value=reader),
    ):
        result = load_and_extract_tender_pdf(
            storage,
            document_id="t-s3",
            storage_key="tenders/t-s3/rfp.pdf",
            filename="rfp.pdf",
        )

    storage.download_bytes.assert_called_once_with(
        "tenders/t-s3/rfp.pdf",
        max_bytes=50 * 1024 * 1024,
    )
    assert result.total_pages == 1
    assert "signed compliance declaration" in result.pages[0].text
