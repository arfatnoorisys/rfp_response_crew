"""Document text extraction and safe cleaning for PDF, Markdown, DOCX, CSV, and XLSX."""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from typing import Literal

import docx
import openpyxl
from pypdf import PdfReader

from src.schemas.knowledge import ExtractedPage, ExtractionResult, SupportedFormat

_LOW_TEXT_THRESHOLD = 40
_MULTI_BLANK_RE = re.compile(r"\n{3,}")
_HORIZONTAL_WS_RE = re.compile(r"[ \t]+")


class ExtractionError(RuntimeError):
    """Raised when a document cannot be parsed or yields no readable structure."""


def clean_text(text: str) -> str:
    """Normalize whitespace while preserving paragraph boundaries, headings, and tables."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_HORIZONTAL_WS_RE.sub(" ", line).strip() for line in normalized.split("\n")]
    joined = "\n".join(lines)
    return _MULTI_BLANK_RE.sub("\n\n", joined).strip()


def _detect_repeated_edge_lines(page_texts: list[str], *, position: str) -> set[str]:
    """Identify short header/footer lines repeated across >= 60% of pages (min 3 pages)."""
    if len(page_texts) < 3:
        return set()
    candidates: list[str] = []
    for raw in page_texts:
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines:
            continue
        edge = lines[0] if position == "head" else lines[-1]
        if 3 <= len(edge) <= 100:
            candidates.append(edge)
    if not candidates:
        return set()
    counts = Counter(candidates)
    threshold = max(3, int(len(page_texts) * 0.6))
    return {line for line, count in counts.items() if count >= threshold}


def _strip_repeated_edges(pages: list[ExtractedPage]) -> list[ExtractedPage]:
    """Safely remove repeated headers/footers across PDF pages without losing page numbers."""
    raw_texts = [p.text for p in pages if p.text.strip()]
    repeated_heads = _detect_repeated_edge_lines(raw_texts, position="head")
    repeated_tails = _detect_repeated_edge_lines(raw_texts, position="tail")
    if not repeated_heads and not repeated_tails:
        return pages

    cleaned_pages: list[ExtractedPage] = []
    for page in pages:
        lines = page.text.splitlines()
        if lines and lines[0].strip() in repeated_heads:
            lines = lines[1:]
        if lines and lines[-1].strip() in repeated_tails:
            lines = lines[:-1]
        new_text = clean_text("\n".join(lines))
        cleaned_pages.append(
            page.model_copy(update={"text": new_text, "char_count": len(new_text)})
        )
    return cleaned_pages


def extract_pdf(document_id: str, data: bytes, *, max_pages: int = 500) -> ExtractionResult:
    """Extract PDF page by page with 1-based physical page numbers and scan/empty detection."""
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise ExtractionError(f"Failed to open PDF: {exc}") from exc

    if len(reader.pages) > max_pages:
        raise ExtractionError(
            f"PDF exceeds maximum supported page count ({len(reader.pages)} > {max_pages})."
        )

    if len(reader.pages) == 0:
        return ExtractionResult(
            pages=[],
            full_text="",
            total_pages=0,
            needs_manual_review=True,
            warnings=["PDF has 0 pages."],
        )

    pages: list[ExtractedPage] = []
    empty_pages: list[int] = []
    low_text_pages: list[int] = []
    likely_scanned_pages: list[int] = []
    warnings: list[str] = []

    for idx, page in enumerate(reader.pages, start=1):
        try:
            raw_text = page.extract_text() or ""
            text = clean_text(raw_text)
            non_ws_len = len("".join(text.split()))

            has_images = False
            try:
                has_images = bool(getattr(page, "images", []))
            except Exception:
                has_images = False

            status: Literal["ok", "empty", "low_text", "likely_scanned", "error"]
            if non_ws_len == 0:
                if has_images:
                    status = "likely_scanned"
                    warning = (
                        f"Page {idx} appears to be scanned/image-only "
                        "(requires manual review or future OCR)."
                    )
                    likely_scanned_pages.append(idx)
                else:
                    status = "empty"
                    warning = f"Page {idx} has no extractable text."
                    empty_pages.append(idx)
                warnings.append(warning)
            elif non_ws_len < _LOW_TEXT_THRESHOLD:
                if has_images:
                    status = "likely_scanned"
                    warning = (
                        f"Page {idx} has very little text ({non_ws_len} chars) with images; "
                        "likely scanned (requires manual review or future OCR)."
                    )
                    likely_scanned_pages.append(idx)
                else:
                    status = "low_text"
                    warning = f"Page {idx} has very little extracted text ({non_ws_len} chars)."
                    low_text_pages.append(idx)
                warnings.append(warning)
            else:
                status = "ok"
                warning = None

            pages.append(
                ExtractedPage(
                    document_id=document_id,
                    page_number=idx,
                    text=text,
                    char_count=len(text),
                    status=status,
                    warning=warning,
                )
            )
        except Exception as exc:
            warning = f"Page {idx} extraction error: {exc}"
            warnings.append(warning)
            pages.append(
                ExtractedPage(
                    document_id=document_id,
                    page_number=idx,
                    text="",
                    char_count=0,
                    status="error",
                    warning=warning,
                )
            )

    pages = _strip_repeated_edges(pages)
    non_empty_texts = [p.text for p in pages if p.text]
    full_text = "\n\n".join(non_empty_texts)
    all_empty = len(non_empty_texts) == 0
    if all_empty:
        warnings.append("PDF contains no extractable text across all pages.")

    needs_review = (
        all_empty or bool(likely_scanned_pages) or any(p.status == "error" for p in pages)
    )
    return ExtractionResult(
        pages=pages,
        full_text=full_text,
        total_pages=len(pages),
        empty_pages=empty_pages,
        low_text_pages=low_text_pages,
        likely_scanned_pages=likely_scanned_pages,
        needs_manual_review=needs_review,
        warnings=warnings,
    )


def _extract_docx(document_id: str, data: bytes) -> ExtractionResult:
    """Extract paragraphs and tables from a DOCX file."""
    try:
        doc = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ExtractionError(f"Failed to read DOCX: {exc}") from exc

    parts: list[str] = []
    for para in doc.paragraphs:
        txt = para.text.strip()
        if not txt:
            continue
        style_name = (para.style.name or "").lower() if para.style else ""
        if style_name.startswith("heading"):
            parts.append(f"## {txt}")
        else:
            parts.append(txt)

    for table in doc.tables:
        for row in table.rows:
            cells = [" ".join(cell.text.split()) for cell in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))

    cleaned = clean_text("\n\n".join(parts))
    status: Literal["ok", "empty", "low_text", "likely_scanned", "error"] = (
        "ok" if cleaned else "empty"
    )
    warnings = [] if cleaned else ["DOCX document contains no extractable text."]
    page = ExtractedPage(
        document_id=document_id,
        page_number=1,
        text=cleaned,
        char_count=len(cleaned),
        status=status,
        warning=warnings[0] if warnings else None,
    )
    return ExtractionResult(
        pages=[page],
        full_text=cleaned,
        total_pages=1,
        empty_pages=[1] if not cleaned else [],
        needs_manual_review=not bool(cleaned),
        warnings=warnings,
    )


def _extract_csv(document_id: str, data: bytes) -> ExtractionResult:
    """Extract CSV rows as readable pipe-delimited text."""
    text_data = data.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text_data))
    lines = [" | ".join(cell.strip() for cell in row) for row in reader if any(row)]
    cleaned = clean_text("\n".join(lines))
    status: Literal["ok", "empty", "low_text", "likely_scanned", "error"] = (
        "ok" if cleaned else "empty"
    )
    warnings = [] if cleaned else ["CSV file contains no rows."]
    page = ExtractedPage(
        document_id=document_id,
        page_number=1,
        text=cleaned,
        char_count=len(cleaned),
        status=status,
        warning=warnings[0] if warnings else None,
    )
    return ExtractionResult(
        pages=[page],
        full_text=cleaned,
        total_pages=1,
        empty_pages=[1] if not cleaned else [],
        needs_manual_review=not bool(cleaned),
        warnings=warnings,
    )


def _extract_xlsx(document_id: str, data: bytes) -> ExtractionResult:
    """Extract XLSX sheets and cells as readable text (read-only, data_only)."""
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise ExtractionError(f"Failed to read XLSX: {exc}") from exc

    try:
        sheet_blocks: list[str] = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows: list[str] = []
            for row in ws.iter_rows(values_only=True):
                cells = ["" if val is None else str(val).strip() for val in row]
                if any(cells):
                    rows.append(" | ".join(cells))
            if rows:
                sheet_blocks.append(f"## Sheet: {sheet_name}\n" + "\n".join(rows))
    finally:
        wb.close()

    cleaned = clean_text("\n\n".join(sheet_blocks))
    status: Literal["ok", "empty", "low_text", "likely_scanned", "error"] = (
        "ok" if cleaned else "empty"
    )
    warnings = [] if cleaned else ["XLSX workbook contains no cell values."]
    page = ExtractedPage(
        document_id=document_id,
        page_number=1,
        text=cleaned,
        char_count=len(cleaned),
        status=status,
        warning=warnings[0] if warnings else None,
    )
    return ExtractionResult(
        pages=[page],
        full_text=cleaned,
        total_pages=1,
        empty_pages=[1] if not cleaned else [],
        needs_manual_review=not bool(cleaned),
        warnings=warnings,
    )


def _extract_markdown(document_id: str, data: bytes) -> ExtractionResult:
    """Extract Markdown text."""
    cleaned = clean_text(data.decode("utf-8-sig"))
    status: Literal["ok", "empty", "low_text", "likely_scanned", "error"] = (
        "ok" if cleaned else "empty"
    )
    warnings = [] if cleaned else ["Markdown file is empty."]
    page = ExtractedPage(
        document_id=document_id,
        page_number=1,
        text=cleaned,
        char_count=len(cleaned),
        status=status,
        warning=warnings[0] if warnings else None,
    )
    return ExtractionResult(
        pages=[page],
        full_text=cleaned,
        total_pages=1,
        empty_pages=[1] if not cleaned else [],
        needs_manual_review=not bool(cleaned),
        warnings=warnings,
    )


def extract_document(
    document_id: str,
    data: bytes,
    file_format: SupportedFormat,
) -> ExtractionResult:
    """Dispatch extraction by validated file format, preserving page references."""
    if file_format == "pdf":
        return extract_pdf(document_id, data)
    if file_format == "docx":
        return _extract_docx(document_id, data)
    if file_format == "csv":
        return _extract_csv(document_id, data)
    if file_format == "xlsx":
        return _extract_xlsx(document_id, data)
    if file_format == "md":
        return _extract_markdown(document_id, data)
    raise ExtractionError(f"Unsupported format for extraction: {file_format}")
