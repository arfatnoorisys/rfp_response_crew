"""Unit tests for PDF/DOCX/CSV/XLSX/MD extraction, cleaning, and chunking."""

import io
from unittest.mock import MagicMock, patch

import docx
import openpyxl
from pypdf import PdfWriter

from src.services.chunking import chunk_extracted_document
from src.services.extraction import clean_text, extract_document


def _blank_pdf_bytes(num_pages: int = 2) -> bytes:
    writer = PdfWriter()
    for _ in range(num_pages):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_clean_text_preserves_paragraphs_and_normalizes_whitespace() -> None:
    """clean_text collapses excessive blank lines and horizontal spaces while keeping paragraphs."""
    raw = "Line   one  \r\n\r\n\r\n\r\nLine\t\ttwo\n"
    assert clean_text(raw) == "Line one\n\nLine two"


def test_pdf_empty_and_scanned_page_detection() -> None:
    """Blank PDFs and image-only pages are detected and flagged for manual review."""
    blank_pdf = _blank_pdf_bytes(2)
    result = extract_document("doc-1", blank_pdf, "pdf")
    assert result.total_pages == 2
    assert result.empty_pages == [1, 2]
    assert result.needs_manual_review is True
    assert all(p.page_number in {1, 2} for p in result.pages)

    # Simulate a 4-page PDF with repeated header/footer on 3 text pages + 1 scanned page
    mock_pages = []
    for i, text in enumerate(
        [
            (
                "Confidential Header\n\n# 1. Overview\n"
                "Noorisys delivered a mobile money wallet.\n\nFooter"
            ),
            "Confidential Header\n\nPayment settlement architecture and API gateway.\n\nFooter",
            "Confidential Header\n\nISO 27001 compliance and SLA commitments.\n\nFooter",
            "",
        ],
        start=1,
    ):
        p = MagicMock()
        p.extract_text.return_value = text
        p.images = [MagicMock()] if i == 4 else []
        mock_pages.append(p)

    mock_reader = MagicMock()
    mock_reader.pages = mock_pages

    with patch("src.services.extraction.PdfReader", return_value=mock_reader):
        res = extract_document("doc-2", b"%PDF-1.4", "pdf")

    assert res.total_pages == 4
    assert res.likely_scanned_pages == [4]
    assert res.needs_manual_review is True
    assert "Confidential Header" not in res.pages[0].text
    assert "Footer" not in res.pages[0].text
    assert res.pages[0].page_number == 1
    assert res.pages[1].page_number == 2


def test_docx_csv_xlsx_markdown_extraction() -> None:
    """Extracts DOCX, CSV, XLSX, and Markdown into structured readable text."""
    d_buf = io.BytesIO()
    d = docx.Document()
    d.add_heading("Architecture", level=1)
    d.add_paragraph("Microservices-free modular monolith.")
    d.save(d_buf)
    docx_res = extract_document("d1", d_buf.getvalue(), "docx")
    assert "## Architecture" in docx_res.full_text
    assert "modular monolith" in docx_res.full_text

    csv_res = extract_document("c1", b"Module,Role,Hours\nAuth,Tech Lead,24\n", "csv")
    assert "Auth | Tech Lead | 24" in csv_res.full_text

    x_buf = io.BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Estimates"
    ws.append(["Module", "Hours"])
    ws.append(["Portal", 100])
    wb.save(x_buf)
    xlsx_res = extract_document("x1", x_buf.getvalue(), "xlsx")
    assert "## Sheet: Estimates" in xlsx_res.full_text
    assert "Portal | 100" in xlsx_res.full_text

    md_res = extract_document("m1", b"# Case Study\n\nDelivered in 2025.", "md")
    assert "# Case Study" in md_res.full_text


def test_chunking_preserves_page_references_headings_and_attribution() -> None:
    """Chunking preserves 1-based page ranges, section headings, and source metadata."""
    md = (
        "# 1. Mobile Payments\n\n"
        + ("Noorisys built a high-throughput mobile money platform. " * 12)
        + "\n\n# 2. Security & Compliance\n\n"
        + ("PCI-DSS and BCEAO regulatory compliance controls were implemented. " * 12)
    )
    extraction = extract_document("doc-123", md.encode("utf-8"), "md")
    chunks = chunk_extracted_document(
        extraction,
        document_id="doc-123",
        title="Mobile Money Case Study",
        data_classification="production",
        language="en",
        version=2,
        source_url="https://noorisys.com/cases/mobile-money",
        chunk_size=350,
        chunk_overlap=80,
    )
    assert len(chunks) >= 2
    for idx, ch in enumerate(chunks):
        assert ch.chunk_index == idx
        assert ch.page_start == 1
        assert ch.page_end == 1
        assert len(ch.content_hash) == 64
        assert ch.metadata["document_id"] == "doc-123"
        assert ch.metadata["title"] == "Mobile Money Case Study"
        assert ch.metadata["source_url"] == "https://noorisys.com/cases/mobile-money"
        assert ch.metadata["data_classification"] == "production"
        assert ch.metadata["language"] == "en"
        assert ch.metadata["version"] == 2
    assert any(ch.section_heading == "1. Mobile Payments" for ch in chunks)
    assert any(ch.section_heading == "2. Security & Compliance" for ch in chunks)
