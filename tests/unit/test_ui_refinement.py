"""Unit and AppTest checks for Phase 4 UI refinement and simplified Document Upload."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from streamlit.testing.v1 import AppTest

from src.ui.context import DATE_FORMAT, format_language
from src.ui.upload_helpers import (
    build_upload_metadata,
    language_filter_label,
    resolve_document_title,
)

_PAGES_DIR = Path(__file__).resolve().parents[2] / "src" / "ui" / "pages"


def test_upload_metadata_defaults_and_isolation_per_category() -> None:
    """Each upload category assigns safe internal defaults and validates required fields."""
    tender = build_upload_metadata(
        "Tender PDFs",
        filename="gov-portal.pdf",
        file_count=1,
        language="fr",
    )
    assert tender.document_type == "tender"
    assert tender.data_classification == "tender_test_data"
    assert tender.language == "fr"

    proposal = build_upload_metadata(
        "Proposal examples",
        filename="sample-proposal.docx",
        file_count=2,
        optional_title="Should Be Ignored For Multi",
        language="en",
    )
    assert proposal.document_type == "proposal"
    assert proposal.data_classification == "synthetic_test_data"
    assert proposal.approval_status == "pending_review"
    assert proposal.title == "sample-proposal.docx"

    case = build_upload_metadata(
        "Company case studies",
        filename="fintech.pdf",
        file_count=1,
        optional_title="Noorisys Fintech Case",
        language="en",
        source_url="https://noorisys.com/cases/fintech",
    )
    assert case.document_type == "case_study"
    assert case.data_classification == "production"
    assert case.approval_status == "pending_review"
    assert case.source_type == "noorisys_website"
    assert case.source_url == "https://noorisys.com/cases/fintech"
    assert case.title == "Noorisys Fintech Case"

    with pytest.raises(ValueError, match="Source URL is required"):
        build_upload_metadata(
            "Company case studies",
            filename="fintech.pdf",
            file_count=1,
            source_url="   ",
        )

    tender_id = uuid4()
    ak = build_upload_metadata(
        "Answer keys (Benchmark)",
        filename="ak.xlsx",
        file_count=1,
        associated_tender_id=tender_id,
    )
    assert ak.document_type == "answer_key"
    assert ak.data_classification == "benchmark_confidential"
    assert ak.associated_tender_id == tender_id

    tle = build_upload_metadata(
        "Tech lead estimates (Benchmark)",
        filename="tle.csv",
        file_count=1,
        associated_tender_id=tender_id,
    )
    assert tle.document_type == "tech_lead_estimate"
    assert tle.data_classification == "benchmark_confidential"
    assert tle.associated_tender_id == tender_id

    with pytest.raises(ValueError, match="associated tender"):
        build_upload_metadata(
            "Answer keys (Benchmark)",
            filename="ak.xlsx",
            file_count=1,
            associated_tender_id=None,
        )


def test_title_resolution_and_language_labels() -> None:
    """Title defaults to filename for multi/blank uploads; language labels are readable."""
    assert resolve_document_title("a.pdf", "Custom Title", 1) == "Custom Title"
    assert resolve_document_title("a.pdf", "   ", 1) == "a.pdf"
    assert resolve_document_title("a.pdf", "Custom Title", 3) == "a.pdf"

    assert format_language("en") == "English"
    assert format_language("fr") == "French"
    assert language_filter_label("All") == "All"
    assert language_filter_label("en") == "English"
    assert language_filter_label("fr") == "French"
    assert DATE_FORMAT == "DD/MM/YYYY"


def test_upload_page_shows_context_aware_fields() -> None:
    """Document Upload page exposes only category-relevant fields and hides internal metadata."""
    upload_path = _PAGES_DIR / "upload.py"
    with (
        patch("src.ui.context.is_database_configured", return_value=True),
        patch("src.ui.context.try_get_pipeline", return_value=(MagicMock(), None)),
        patch("src.ui.context.run_db_or_stop", return_value=[]),
    ):
        at = AppTest.from_file(upload_path, default_timeout=10).run()
        assert not at.exception

        # Default category (Company case studies): Language + Source URL *, no classification
        labels = [sb.label for sb in at.selectbox] + [ti.label for ti in at.text_input]
        assert "Document category" in labels
        assert "Language" in labels
        assert "Source URL *" in labels
        assert "Data classification" not in labels
        assert "Approval status" not in labels

        # Switch to Tender PDFs: hides Source URL *
        at.selectbox(key="upload_workflow").select("Tender PDFs").run()
        assert not at.exception
        ti_labels = [ti.label for ti in at.text_input]
        assert "Source URL *" not in ti_labels
        assert "Language" in [sb.label for sb in at.selectbox]

        # Switch to Answer keys (Benchmark): hides Language and Source URL *
        at.selectbox(key="upload_workflow").select("Answer keys (Benchmark)").run()
        assert not at.exception
        assert "Language" not in [sb.label for sb in at.selectbox]
        assert "Source URL *" not in [ti.label for ti in at.text_input]


def test_source_url_scheme_validation_and_server_format_enforcement() -> None:
    """source_url requires http/https and DocumentPipelineService enforces category formats."""
    from pydantic import ValidationError

    from src.config import Settings
    from src.schemas.knowledge import DocumentUploadInput
    from src.services.document_pipeline import DocumentPipelineService
    from src.services.file_validation import FileValidationError

    for bad_url in ("not-a-url", "javascript:alert(1)", "ftp://example.com/file"):
        with pytest.raises((ValidationError, ValueError), match="http:// or https://"):
            build_upload_metadata(
                "Company case studies",
                filename="case.pdf",
                file_count=1,
                source_url=bad_url,
            )

    pipeline = DocumentPipelineService(
        storage=MagicMock(),
        embedder=MagicMock(),
        settings=Settings(_env_file=None),
    )
    tender_meta = DocumentUploadInput(
        title="Tender",
        document_type="tender",
        data_classification="tender_test_data",
        language="en",
    )
    with pytest.raises(FileValidationError, match="not allowed"):
        pipeline.upload_and_process(
            MagicMock(),
            filename="not-a-pdf.csv",
            data=b"col1,col2\n1,2\n",
            metadata=tender_meta,
        )


def test_benchmarks_page_blocks_unauthenticated_production() -> None:
    """Benchmark Management blocks access in production when user is not authenticated."""
    from src.config import Settings

    bench_path = _PAGES_DIR / "benchmarks.py"
    prod_settings = Settings(_env_file=None, app_env="production")
    with patch("src.ui.context.get_cached_settings", return_value=prod_settings):
        at = AppTest.from_file(bench_path, default_timeout=10).run()
    assert not at.exception
    assert any("requires authentication in production" in e.value for e in at.error)


def test_all_ui_forms_disable_enter_to_submit_and_dates_use_dd_mm_yyyy() -> None:
    """Every st.form sets enter_to_submit=False and every st.date_input uses DATE_FORMAT."""
    for page_file in _PAGES_DIR.glob("*.py"):
        src_text = page_file.read_text(encoding="utf-8")
        if "st.form(" in src_text:
            assert "enter_to_submit=False" in src_text, (
                f"{page_file.name} missing enter_to_submit=False"
            )
        if "date_input(" in src_text:
            assert "format=DATE_FORMAT" in src_text, f"{page_file.name} missing format=DATE_FORMAT"
