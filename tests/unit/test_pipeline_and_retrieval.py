"""Unit tests for Phase 4 embeddings, pipeline isolation, retrieval filters, and business config."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from streamlit.testing.v1 import AppTest

from src.config import Settings
from src.database.models.library_chunk import LibraryChunk
from src.database.models.library_document import LibraryDocument
from src.providers.base import ProviderAuthError, ProviderResponseError
from src.providers.embeddings import GeminiEmbeddingProvider
from src.schemas.knowledge import (
    DEFAULT_PROPOSAL_SECTIONS,
    DocumentUploadInput,
    EstimationTemplateItem,
    RateCardCreate,
    RateCardEntry,
)
from src.services.business_config import compute_deterministic_estimate, create_rate_card
from src.services.document_pipeline import DocumentPipelineService, DuplicateDocumentError
from src.services.retrieval import RetrievalService


def test_benchmark_and_tender_classification_isolation_rules() -> None:
    """Benchmarks cannot be production knowledge and require an associated tender."""
    tender_id = uuid4()
    with pytest.raises(ValidationError, match="benchmark_confidential"):
        DocumentUploadInput(
            title="Answer Key 1",
            document_type="answer_key",
            data_classification="production",
            language="en",
            associated_tender_id=tender_id,
        )

    with pytest.raises(ValidationError, match="associated with an existing tender"):
        DocumentUploadInput(
            title="Tech Lead Estimate 1",
            document_type="tech_lead_estimate",
            data_classification="benchmark_confidential",
            language="en",
            associated_tender_id=None,
        )

    with pytest.raises(ValidationError, match="production"):
        DocumentUploadInput(
            title="Tender 1",
            document_type="tender",
            data_classification="production",
            language="en",
        )

    valid_bench = DocumentUploadInput(
        title="Answer Key 1",
        document_type="answer_key",
        data_classification="benchmark_confidential",
        language="fr",
        associated_tender_id=tender_id,
    )
    assert valid_bench.data_classification == "benchmark_confidential"


def test_gemini_embedding_provider_validation_and_batching() -> None:
    """GeminiEmbeddingProvider validates dimensions, batches calls, and maps auth errors."""
    unconfigured = GeminiEmbeddingProvider(api_key=None)
    with pytest.raises(ProviderAuthError):
        unconfigured.embed_query("hello")

    mock_client = MagicMock()
    mock_client.embed_documents.return_value = [[0.1, 0.2, 0.3, 0.4], [0.5, 0.6, 0.7, 0.8]]
    mock_client.embed_query.return_value = [0.1, 0.2, 0.3, 0.4]

    provider = GeminiEmbeddingProvider(
        api_key="test-key",
        model_name="gemini-embedding-001",
        dimensions=4,
        batch_size=2,
        client_factory=lambda **_: mock_client,
    )
    assert provider.fingerprint == "gemini:gemini-embedding-001:4"
    vecs = provider.embed_documents(["a", "b"])
    assert len(vecs) == 2
    assert provider.embed_query("query") == [0.1, 0.2, 0.3, 0.4]

    mock_client.embed_query.return_value = [0.1, 0.2]  # wrong dimension
    with pytest.raises(ProviderResponseError, match="Expected 4-dim"):
        provider.embed_query("query")


def test_pipeline_duplicate_detection_and_embedding_reuse() -> None:
    """Pipeline rejects duplicates and reuses embeddings on reprocess when content hash matches."""
    storage = MagicMock()
    embedder = MagicMock()
    embedder.model_name = "gemini-embedding-001"
    embedder.dimensions = 4
    embedder.fingerprint = "gemini:gemini-embedding-001:4"
    embedder.embed_documents.return_value = [[0.1, 0.2, 0.3, 0.4]]

    pipeline = DocumentPipelineService(
        storage=storage,
        embedder=embedder,
        settings=Settings(_env_file=None),
    )

    session = MagicMock()
    session.scalar.return_value = MagicMock(id=uuid4(), title="Existing Doc")
    with pytest.raises(DuplicateDocumentError):
        pipeline.upload_and_process(
            session,
            filename="case.md",
            data=b"# Title\nSome content",
            metadata=DocumentUploadInput(
                title="Case",
                document_type="case_study",
                data_classification="production",
                language="en",
            ),
        )

    # Test embedding reuse during reprocess_document
    doc_id = uuid4()
    md_bytes = b"# Mobile Banking\n\nNoorisys delivered a secure mobile banking platform."
    from src.services.extraction import extract_document

    ext = extract_document(str(doc_id), md_bytes, "md")
    from src.services.chunking import chunk_extracted_document

    expected_chunks = chunk_extracted_document(
        ext,
        document_id=str(doc_id),
        title="Mobile Banking",
        data_classification="production",
        language="en",
        version=1,
    )
    doc = LibraryDocument(
        id=doc_id,
        title="Mobile Banking",
        document_type="case_study",
        data_classification="production",
        approval_status="approved",
        language="en",
        original_filename="mb.md",
        storage_key=f"case-studies/noorisys-public/{doc_id}/v1/mb.md",
        content_hash="a" * 64,
        file_format="md",
        version=1,
        is_latest=True,
        extraction_metadata=ext.model_dump(mode="json"),
        ingestion_status="failed",
    )
    existing_chunk = LibraryChunk(
        document_id=doc_id,
        chunk_index=0,
        content=expected_chunks[0].content,
        content_hash=expected_chunks[0].content_hash,
        embedding_fingerprint="gemini:gemini-embedding-001:4",
        embedding=[0.9, 0.8, 0.7, 0.6],
    )
    session2 = MagicMock()
    session2.get.return_value = doc
    session2.scalars.return_value.all.return_value = [existing_chunk]

    embedder.embed_documents.reset_mock()
    pipeline.reprocess_document(session2, doc_id)
    embedder.embed_documents.assert_not_called()
    assert doc.ingestion_status == "indexed"


def test_retrieval_service_enforces_benchmark_and_archive_isolation() -> None:
    """RetrievalService SQL query always filters out benchmarks, tenders, and archived docs."""
    embedder = MagicMock()
    embedder.dimensions = 4
    embedder.embed_query.return_value = [0.1, 0.2, 0.3, 0.4]

    service = RetrievalService(embedder=embedder, settings=Settings(_env_file=None))
    session = MagicMock()
    session.execute.return_value.all.return_value = []

    service.search(session, "mobile payment", language="fr", include_synthetic=True)
    executed_stmt = session.execute.call_args[0][0]
    sql_text = str(executed_stmt)
    assert "library_documents.document_type IN" in sql_text
    assert "library_documents.data_classification IN" in sql_text
    assert "library_documents.approval_status !=" in sql_text
    assert "library_documents.ingestion_status !=" in sql_text
    assert "library_documents.is_latest IS true" in sql_text


def test_deterministic_estimation_and_rate_card_validation(default_settings: Settings) -> None:
    """Rate cards reject negative rates/duplicates and estimation math is deterministic."""
    with pytest.raises(ValidationError):
        RateCardEntry(role="Tech Lead", hourly_rate_usd=Decimal("-10"))

    session = MagicMock()
    session.scalar.return_value = 0
    with pytest.raises(ValueError, match="Duplicate role"):
        create_rate_card(
            session,
            RateCardCreate(
                effective_date=date(2026, 12, 1),
                entries=[
                    RateCardEntry(role="Tech Lead", hourly_rate_usd=Decimal("100")),
                    RateCardEntry(role="tech lead", hourly_rate_usd=Decimal("120")),
                ],
            ),
            settings=default_settings,
        )

    items = [
        EstimationTemplateItem(module="Portal", role="Tech Lead", estimated_hours=Decimal("10")),
        EstimationTemplateItem(module="API", role="Developer", estimated_hours=Decimal("20")),
    ]
    result = compute_deterministic_estimate(
        items,
        Decimal("10"),
        {"Tech Lead": Decimal("100"), "Developer": Decimal("50")},
    )
    assert result["total_hours"] == Decimal("30.00")
    assert result["base_cost_usd"] == Decimal("2000.00")
    assert result["contingency_usd"] == Decimal("200.00")
    assert result["total_cost_usd"] == Decimal("2200.00")
    assert len(DEFAULT_PROPOSAL_SECTIONS) == 9


def test_streamlit_multipage_app_renders_without_database(isolated_env: None) -> None:
    """Multipage Streamlit app degrades gracefully when DATABASE_URL is not configured."""
    from unittest.mock import patch

    app_path = Path(__file__).resolve().parents[2] / "app.py"
    with patch("src.ui.context.is_database_configured", return_value=False):
        at = AppTest.from_file(app_path, default_timeout=10).run()
    assert not at.exception


def test_format_ui_error_sanitizes_sql_and_connection_errors() -> None:
    """UI error formatter converts SQL/connection failures into safe actionable messages."""
    from sqlalchemy.exc import OperationalError, ProgrammingError

    from src.ui.context import format_ui_error

    prog_err = ProgrammingError(
        "SELECT * FROM library_chunks", {}, Exception("UndefinedColumn: content_hash")
    )
    assert "alembic upgrade head" in format_ui_error(prog_err)
    assert "SELECT *" not in format_ui_error(prog_err)

    op_err = OperationalError("SELECT 1", {}, Exception("getaddrinfo failed"))
    assert "DATABASE_URL" in format_ui_error(op_err)
    assert "SELECT 1" not in format_ui_error(op_err)

    bucket_err = RuntimeError("Failed to upload object 'k': NoSuchBucket: missing")
    assert "S3 bucket does not exist" in format_ui_error(bucket_err)
