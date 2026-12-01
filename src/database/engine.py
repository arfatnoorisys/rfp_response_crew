"""Database URL resolution and SQLAlchemy engine construction."""

from sqlalchemy import Engine, create_engine
from sqlalchemy.pool import NullPool

from src.config import Settings, get_settings


class DatabaseConfigError(ValueError):
    """Raised when required database configuration is missing or invalid."""


def normalize_sqlalchemy_url(url: str) -> str:
    """Ensure a PostgreSQL connection URL uses the Psycopg 3 SQLAlchemy dialect."""
    cleaned = url.strip()
    if not cleaned:
        raise DatabaseConfigError("Database URL must not be empty.")
    if cleaned.startswith("postgresql+psycopg://"):
        return cleaned
    if cleaned.startswith("postgresql://"):
        return f"postgresql+psycopg://{cleaned.removeprefix('postgresql://')}"
    if cleaned.startswith("postgres://"):
        return f"postgresql+psycopg://{cleaned.removeprefix('postgres://')}"
    return cleaned


def resolve_database_url(settings: Settings) -> str:
    """Return the configured PostgreSQL connection string."""
    if settings.database_url is not None:
        raw = settings.database_url.get_secret_value().strip()
        if raw:
            return raw
    raise DatabaseConfigError("Missing required database configuration: DATABASE_URL.")


def create_db_engine(
    settings: Settings | None = None,
    *,
    use_null_pool: bool = False,
) -> Engine:
    """Create a configured SQLAlchemy Engine without connecting at import time."""
    active_settings = settings or get_settings()
    sa_url = normalize_sqlalchemy_url(resolve_database_url(active_settings))

    if use_null_pool:
        return create_engine(sa_url, poolclass=NullPool)
    return create_engine(sa_url, pool_pre_ping=True)
