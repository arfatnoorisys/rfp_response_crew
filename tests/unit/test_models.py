"""Unit tests for SQLAlchemy models and database URL helpers."""

import pytest

from src.config import Settings
from src.database.base import Base
from src.database.engine import (
    DatabaseConfigError,
    normalize_sqlalchemy_url,
    resolve_database_url,
)
from src.database.models import (  # noqa: F401 - ensure all models are registered
    Approval,
    Draft,
    EstimationTemplate,
    LibraryChunk,
    LibraryDocument,
    ProposalTemplate,
    RateCard,
    Requirement,
    Run,
    RunStep,
)


def test_all_application_tables_registered() -> None:
    """Base.metadata contains all Phase 2 and Phase 4 application tables."""
    expected_tables = {
        "runs",
        "run_steps",
        "requirements",
        "drafts",
        "approvals",
        "library_documents",
        "library_chunks",
        "rate_cards",
        "estimation_templates",
        "proposal_templates",
        "evidence_items",
        "estimates",
        "compliance_reviews",
        "proposal_approvals",
        "proposal_exports",
    }
    assert set(Base.metadata.tables.keys()) == expected_tables


def test_library_models_map_metadata_column_safely() -> None:
    """LibraryDocument and LibraryChunk expose 'metadata' DB column without shadowing Base."""
    assert "metadata" in Base.metadata.tables["library_documents"].columns
    assert "metadata" in Base.metadata.tables["library_chunks"].columns
    assert hasattr(LibraryDocument, "doc_metadata")
    assert hasattr(LibraryChunk, "chunk_metadata")


def test_normalize_sqlalchemy_url_uses_psycopg3() -> None:
    """PostgreSQL URLs are normalized to the postgresql+psycopg dialect."""
    assert normalize_sqlalchemy_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_sqlalchemy_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert (
        normalize_sqlalchemy_url("postgresql+psycopg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    )


def test_normalize_sqlalchemy_url_rejects_empty() -> None:
    """Empty database URLs raise DatabaseConfigError."""
    with pytest.raises(DatabaseConfigError):
        normalize_sqlalchemy_url("   ")


def test_resolve_database_url_returns_configured_url(
    isolated_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resolve_database_url returns DATABASE_URL when configured."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@pooler/db")
    settings = Settings(_env_file=None)
    assert resolve_database_url(settings) == "postgresql://u:p@pooler/db"


def test_resolve_database_url_raises_when_missing(default_settings: Settings) -> None:
    """Missing database URL raises DatabaseConfigError."""
    with pytest.raises(DatabaseConfigError):
        resolve_database_url(default_settings)
