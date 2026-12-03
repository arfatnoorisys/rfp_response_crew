"""Heading- and paragraph-aware chunking with page-reference and source attribution."""

from __future__ import annotations

import re

from src.schemas.knowledge import ExtractionResult, TextChunk
from src.services.file_validation import compute_sha256

_MD_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$")
_NUMBERED_HEADING_RE = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+[A-ZÀ-ÖØ-Ý].{2,80})$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _detect_heading(paragraph: str) -> str | None:
    """Return heading text if a short paragraph looks like a Markdown or numbered heading."""
    first_line = paragraph.splitlines()[0].strip()
    md_match = _MD_HEADING_RE.match(first_line)
    if md_match:
        return md_match.group(1).strip()
    if len(paragraph) <= 90 and "\n" not in paragraph and _NUMBERED_HEADING_RE.match(first_line):
        return first_line
    return None


def _split_oversized_paragraph(paragraph: str, chunk_size: int) -> list[str]:
    """Split an oversized paragraph at sentence boundaries where possible."""
    sentences = _SENTENCE_SPLIT_RE.split(paragraph)
    pieces: list[str] = []
    current = ""
    for sentence in sentences:
        if len(sentence) > chunk_size:
            if current:
                pieces.append(current.strip())
                current = ""
            for i in range(0, len(sentence), chunk_size):
                pieces.append(sentence[i : i + chunk_size].strip())
            continue
        candidate = f"{current} {sentence}".strip() if current else sentence
        if len(candidate) <= chunk_size:
            current = candidate
        else:
            if current:
                pieces.append(current.strip())
            current = sentence
    if current:
        pieces.append(current.strip())
    return [p for p in pieces if p]


def chunk_extracted_document(
    extraction: ExtractionResult,
    *,
    document_id: str,
    title: str,
    data_classification: str,
    language: str,
    version: int,
    source_url: str | None = None,
    chunk_size: int = 1200,
    chunk_overlap: int = 200,
) -> list[TextChunk]:
    """Split extracted pages into overlapping chunks while preserving page and section metadata."""
    units: list[tuple[str, int, str | None]] = []
    current_heading: str | None = None

    for page in extraction.pages:
        if not page.text.strip():
            continue
        paragraphs = [p.strip() for p in page.text.split("\n\n") if p.strip()]
        for para in paragraphs:
            heading = _detect_heading(para)
            if heading:
                current_heading = heading
            if len(para) > chunk_size:
                for sub in _split_oversized_paragraph(para, chunk_size):
                    units.append((sub, page.page_number, current_heading))
            else:
                units.append((para, page.page_number, current_heading))

    if not units:
        return []

    chunks: list[TextChunk] = []
    buf: list[tuple[str, int, str | None]] = []
    buf_len = 0

    def _flush(items: list[tuple[str, int, str | None]]) -> None:
        if not items:
            return
        content = "\n\n".join(text for text, _, _ in items).strip()
        if not content:
            return
        page_nums = [pg for _, pg, _ in items]
        headings = [h for _, _, h in items if h]
        section_heading = headings[-1] if headings else None
        chunks.append(
            TextChunk(
                chunk_index=len(chunks),
                content=content,
                content_hash=compute_sha256(content.encode("utf-8")),
                page_start=min(page_nums),
                page_end=max(page_nums),
                section_heading=section_heading,
                metadata={
                    "document_id": document_id,
                    "title": title,
                    "source_url": source_url,
                    "data_classification": data_classification,
                    "language": language,
                    "version": version,
                    "section_heading": section_heading,
                },
            )
        )

    for text, page_num, heading in units:
        addition = len(text) + (2 if buf else 0)
        if buf and buf_len + addition > chunk_size:
            _flush(buf)
            # Retain trailing units up to chunk_overlap characters for context continuity.
            overlap_buf: list[tuple[str, int, str | None]] = []
            overlap_len = 0
            if chunk_overlap > 0:
                for item in reversed(buf):
                    item_len = len(item[0]) + (2 if overlap_buf else 0)
                    if overlap_len + item_len > chunk_overlap:
                        break
                    overlap_buf.insert(0, item)
                    overlap_len += item_len
            buf = overlap_buf
            buf_len = overlap_len

        buf.append((text, page_num, heading))
        buf_len += len(text) + (2 if len(buf) > 1 else 0)

    _flush(buf)
    return chunks
