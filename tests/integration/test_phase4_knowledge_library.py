"""Optional Phase 4 integration tests against live Neon PostgreSQL + pgvector."""

from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import sessionmaker

from src.config import get_settings
from src.database.engine import create_db_engine
from src.database.models import LibraryDocument, RateCard
from src.database.session import session_scope
from src.schemas.knowledge import DocumentUploadInput, RateCardCreate, RateCardEntry
from src.services.business_config import create_rate_card
from src.services.document_pipeline import DocumentPipelineService
from src.services.retrieval import RetrievalService


def _require_database() -> None:
    settings = get_settings()
    if settings.database_url is None or not settings.database_url.get_secret_value().strip():
        pytest.skip("DATABASE_URL is not configured for integration tests.")


def test_phase4_pgvector_retrieval_and_benchmark_isolation_roundtrip() -> None:
    """End-to-end DB round-trip for upload, EN/FR retrieval, archive, and benchmark isolation."""
    _require_database()
    settings = get_settings()
    engine = create_db_engine(settings)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    mock_storage = MagicMock()
    mock_embedder = MagicMock()
    mock_embedder.model_name = "gemini-embedding-001"
    mock_embedder.dimensions = 4
    mock_embedder.fingerprint = "gemini:gemini-embedding-001:4"
    mock_embedder.embed_documents.return_value = [[0.9, 0.1, 0.0, 0.0]]
    mock_embedder.embed_query.return_value = [0.9, 0.1, 0.0, 0.0]

    pipeline = DocumentPipelineService(
        storage=mock_storage, embedder=mock_embedder, settings=settings
    )
    retrieval = RetrievalService(embedder=mock_embedder, settings=settings)

    created_doc_ids: list[object] = []
    created_rc_ids: list[object] = []

    try:
        with session_scope(factory) as session:
            tender = pipeline.upload_and_process(
                session,
                filename="tender.pdf",
                data=b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF",
                metadata=DocumentUploadInput(
                    title="Test Tender Portal",
                    document_type="tender",
                    data_classification="tender_test_data",
                    language="en",
                    approval_status="approved",
                ),
            )
            created_doc_ids.append(tender.id)

            bench = pipeline.upload_and_process(
                session,
                filename="ak.md",
                data=b"# Secret Answer Key\nExpected mobile payment requirements.",
                metadata=DocumentUploadInput(
                    title="Secret Answer Key",
                    document_type="answer_key",
                    data_classification="benchmark_confidential",
                    language="en",
                    approval_status="approved",
                    associated_tender_id=tender.id,
                ),
            )
            created_doc_ids.append(bench.id)

            cs_fr = pipeline.upload_and_process(
                session,
                filename="case-fr.md",
                data=b"# Paiement Mobile\nNoorisys a deploye une plateforme de paiement mobile.",
                metadata=DocumentUploadInput(
                    title="Reference Paiement Mobile",
                    document_type="case_study",
                    data_classification="production",
                    language="fr",
                    source_url="https://noorisys.com/cases/mobile-fr",
                    approval_status="approved",
                ),
            )
            created_doc_ids.append(cs_fr.id)

            results = retrieval.search(
                session, "paiements mobiles", language="fr", include_synthetic=True
            )
            titles = [r.document_title for r in results]
            assert "Reference Paiement Mobile" in titles
            assert "Secret Answer Key" not in titles
            assert "Test Tender Portal" not in titles

            pipeline.set_approval_status(session, cs_fr.id, "archived")
            after_archive = retrieval.search(session, "paiements mobiles", language="fr")
            assert all(r.document_id != cs_fr.id for r in after_archive)

            rc = create_rate_card(
                session,
                RateCardCreate(
                    effective_date=date(2026, 12, 1),
                    entries=[RateCardEntry(role="Tech Lead", hourly_rate_usd=Decimal("110"))],
                    activate=True,
                ),
            )
            created_rc_ids.append(rc.id)
    finally:
        with session_scope(factory) as session:
            for did in created_doc_ids:
                obj = session.get(LibraryDocument, did)
                if obj is not None:
                    session.delete(obj)
            for rid in created_rc_ids:
                rc_obj = session.get(RateCard, rid)
                if rc_obj is not None:
                    session.delete(rc_obj)
        engine.dispose()
