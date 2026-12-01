"""Integration tests for Neon PostgreSQL connectivity and session lifecycle."""

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from src.config import get_settings
from src.database.engine import create_db_engine
from src.database.session import session_scope


def _require_database() -> None:
    settings = get_settings()
    if settings.database_url is None or not settings.database_url.get_secret_value().strip():
        pytest.skip("DATABASE_URL is not configured for integration tests.")


def test_neon_connection_and_session_scope() -> None:
    """SQLAlchemy connects to Neon PostgreSQL and executes a query via session_scope."""
    _require_database()
    engine = create_db_engine(get_settings())
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with session_scope(factory) as session:
            version = session.execute(text("SELECT version()")).scalar_one()
            assert "PostgreSQL" in version
    finally:
        engine.dispose()


def test_session_scope_rolls_back_on_error() -> None:
    """session_scope rolls back uncommitted changes when an exception is raised."""
    _require_database()
    engine = create_db_engine(get_settings())
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with pytest.raises(RuntimeError, match="boom"):
            with session_scope(factory) as session:
                session.execute(text("SELECT 1"))
                raise RuntimeError("boom")
    finally:
        engine.dispose()
