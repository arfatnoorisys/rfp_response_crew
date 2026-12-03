"""Unit tests for Phase 4 file validation and S3 storage key helpers."""

import io
import zipfile
from uuid import uuid4

import docx
import openpyxl
import pytest

from src.services.file_validation import FileValidationError, validate_uploaded_file
from src.storage.models import InvalidStorageKeyError
from src.storage.s3 import (
    benchmark_key,
    business_data_key,
    library_proposal_key,
    noorisys_case_study_key,
    tender_document_key,
)


def _make_docx_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    d = docx.Document()
    d.add_paragraph(text)
    d.save(buf)
    return buf.getvalue()


def _make_xlsx_bytes(rows: list[list[object]]) -> bytes:
    buf = io.BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    wb.save(buf)
    return buf.getvalue()


def test_validate_supported_formats() -> None:
    """Valid PDF, MD, DOCX, CSV, and XLSX payloads pass validation and return SHA-256."""
    name, fmt, digest = validate_uploaded_file("tender.pdf", b"%PDF-1.4\n%fake")
    assert (name, fmt) == ("tender.pdf", "pdf")
    assert len(digest) == 64

    _, fmt_md, _ = validate_uploaded_file("notes.md", b"# Heading\nContent")
    assert fmt_md == "md"

    _, fmt_csv, _ = validate_uploaded_file("est.csv", b"module,role,hours\nAuth,Tech Lead,16\n")
    assert fmt_csv == "csv"

    _, fmt_docx, _ = validate_uploaded_file("case.docx", _make_docx_bytes("Hello Noorisys"))
    assert fmt_docx == "docx"

    _, fmt_xlsx, _ = validate_uploaded_file("bench.xlsx", _make_xlsx_bytes([["A", 1]]))
    assert fmt_xlsx == "xlsx"


def test_validate_rejects_invalid_and_malicious_uploads() -> None:
    """Rejects traversal, empty files, oversized files, bad magic bytes, and fake ZIPs."""
    with pytest.raises(InvalidStorageKeyError):
        validate_uploaded_file("../secret.pdf", b"%PDF-1.4")

    with pytest.raises(FileValidationError, match="Unsupported file extension"):
        validate_uploaded_file("script.exe", b"MZ")

    with pytest.raises(FileValidationError, match="empty"):
        validate_uploaded_file("empty.pdf", b"")

    with pytest.raises(FileValidationError, match="size limit"):
        validate_uploaded_file("big.md", b"a" * (2 * 1024 * 1024), max_size_mb=1)

    with pytest.raises(FileValidationError, match="%PDF-"):
        validate_uploaded_file("fake.pdf", b"not a pdf")

    with pytest.raises(FileValidationError, match="MIME type"):
        validate_uploaded_file("doc.pdf", b"%PDF-1.4", mime_type="text/csv")

    fake_zip = io.BytesIO()
    with zipfile.ZipFile(fake_zip, "w") as zf:
        zf.writestr("random.txt", "nope")
    with pytest.raises(FileValidationError, match="Office Open XML"):
        validate_uploaded_file("fake.docx", fake_zip.getvalue())

    with pytest.raises(FileValidationError, match="null bytes"):
        validate_uploaded_file("bad.csv", b"a,b\x00,c")


def test_phase4_s3_key_helpers() -> None:
    """Phase 4 S3 key helpers produce deterministic, versioned, isolated paths."""
    uid = uuid4()
    assert tender_document_key(uid, "original.pdf") == f"tenders/{uid}/original.pdf"
    assert tender_document_key(uid, "original.pdf", version=2) == f"tenders/{uid}/v2/original.pdf"
    assert (
        library_proposal_key(uid, "ex.pdf", is_synthetic=True, version=1)
        == f"proposal-library/synthetic/{uid}/v1/ex.pdf"
    )
    assert (
        library_proposal_key(uid, "prod.pdf", is_synthetic=False, version=1)
        == f"proposal-library/production/{uid}/v1/prod.pdf"
    )
    assert (
        noorisys_case_study_key(uid, "cs.md", version=1)
        == f"case-studies/noorisys-public/{uid}/v1/cs.md"
    )
    assert business_data_key("rate-cards", 3, "rc.json") == "business-data/rate-cards/v3/rc.json"
    assert (
        benchmark_key("answer-keys", uid, "ak.xlsx", version=1)
        == f"validation/answer-keys/{uid}/v1/ak.xlsx"
    )
