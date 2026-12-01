"""Alembic migration environment for RFP Response Crew."""

from logging.config import fileConfig

from sqlalchemy import create_engine, pool

import src.database.models  # noqa: F401 - register all ORM models on Base.metadata
from alembic import context
from src.config import get_settings
from src.database.base import Base
from src.database.engine import normalize_sqlalchemy_url, resolve_database_url

# LangGraph's PostgresSaver manages these tables independently; Alembic must ignore them.
LANGGRAPH_INTERNAL_TABLES = frozenset(
    {
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "checkpoint_migrations",
    }
)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _include_object(
    object_: object,
    name: str | None,
    type_: str,
    reflected: bool,
    compare_to: object | None,
) -> bool:
    """Exclude LangGraph-managed checkpoint tables from Alembic autogeneration."""
    if type_ == "table" and name in LANGGRAPH_INTERNAL_TABLES:
        return False
    return True


def _get_migration_url() -> str:
    """Resolve the database URL securely from application settings."""
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return normalize_sqlalchemy_url(configured)
    return normalize_sqlalchemy_url(resolve_database_url(get_settings()))


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode without opening a database connection."""
    url = _get_migration_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=_include_object,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode using NullPool and direct connection URL."""
    connectable = create_engine(_get_migration_url(), poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            include_object=_include_object,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
