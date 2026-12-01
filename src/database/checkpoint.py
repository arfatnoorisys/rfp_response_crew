"""LangGraph PostgreSQL checkpoint integration using the official PostgresSaver."""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row

from src.config import Settings, get_settings
from src.database.engine import resolve_database_url


def get_checkpoint_db_uri(settings: Settings | None = None) -> str:
    """Return the PostgreSQL connection URI for LangGraph checkpointing."""
    active_settings = settings or get_settings()
    return resolve_database_url(active_settings)


def create_checkpoint_serializer() -> JsonPlusSerializer:
    """Build the LangGraph checkpoint serializer with strict msgpack enforcement."""
    return JsonPlusSerializer(allowed_msgpack_modules=None)


@contextmanager
def open_checkpointer(
    settings: Settings | None = None,
    *,
    setup: bool = False,
) -> Iterator[PostgresSaver]:
    """Open a PostgresSaver backed by a Psycopg 3 connection.

    Configures autocommit=True, prepare_threshold=0, and row_factory=dict_row
    per LangGraph's official PostgresSaver requirements.
    """
    active_settings = settings or get_settings()
    conn_uri = get_checkpoint_db_uri(active_settings)

    with psycopg.connect(
        conn_uri,
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
    ) as conn:
        checkpointer = PostgresSaver(conn, serde=create_checkpoint_serializer())
        if setup:
            checkpointer.setup()
        yield checkpointer


def setup_checkpointer(settings: Settings | None = None) -> None:
    """Idempotently create and migrate LangGraph's internal checkpoint tables."""
    with open_checkpointer(settings=settings, setup=True):
        return
