"""Integration tests for pgvector extension and vector column round-trip."""

from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from src.config import get_settings
from src.database.engine import create_db_engine
from src.database.models import LibraryChunk, LibraryDocument
from src.database.session import session_scope


def _require_database() -> None:
    settings = get_settings()
    if settings.database_url is None or not settings.database_url.get_secret_value().strip():
        pytest.skip("DATABASE_URL is not configured for integration tests.")


def test_pgvector_extension_and_chunk_vector_round_trip() -> None:
    """pgvector extension is enabled and LibraryChunk stores and retrieves vectors."""
    _require_database()
    engine = create_db_engine(get_settings())
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    doc_id = uuid4()

    try:
        with session_scope(factory) as session:
            ext = session.execute(
                text("SELECT extname, extversion FROM pg_extension WHERE extname = 'vector'")
            ).fetchone()
            assert ext is not None
            assert ext[0] == "vector"

            doc = LibraryDocument(
                id=doc_id,
                title="Vector Test Proposal",
                document_type="case_study",
                language="en",
                original_filename="vector-test.pdf",
                storage_key=f"case-studies/{doc_id}/vector-test.pdf",
                content_hash=uuid4().hex + uuid4().hex,
                file_format="pdf",
                doc_metadata={"test": True},
            )
            chunk = LibraryChunk(
                document_id=doc_id,
                chunk_index=0,
                content="Noorisys delivered a core banking platform.",
                page_start=1,
                page_end=2,
                chunk_metadata={"section": "overview"},
                embedding=[0.1, 0.2, 0.3],
            )
            session.add_all([doc, chunk])

        with session_scope(factory) as session:
            loaded = session.query(LibraryChunk).filter_by(document_id=doc_id).one()
            assert loaded.embedding is not None
            assert list(loaded.embedding) == pytest.approx([0.1, 0.2, 0.3], rel=1e-5)
    finally:
        with session_scope(factory) as session:
            doc_obj = session.get(LibraryDocument, doc_id)
            if doc_obj is not None:
                session.delete(doc_obj)
        engine.dispose()
