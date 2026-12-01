"""Integration test proving LangGraph PostgresSaver persistence across reconnect."""

from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from langgraph.checkpoint.base import empty_checkpoint

from src.config import get_settings
from src.database.checkpoint import get_checkpoint_db_uri, open_checkpointer


def _require_database() -> None:
    settings = get_settings()
    if settings.database_url is None or not settings.database_url.get_secret_value().strip():
        pytest.skip("DATABASE_URL is not configured for integration tests.")


def test_langgraph_checkpoint_survives_connection_restart() -> None:
    """A saved LangGraph checkpoint is recoverable from a fresh PostgresSaver instance."""
    _require_database()
    settings = get_settings()
    thread_id = f"phase2-test-{uuid4()}"
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}

    checkpoint = empty_checkpoint()
    checkpoint["id"] = str(uuid4())
    checkpoint["ts"] = datetime.now(UTC).isoformat()
    checkpoint["channel_values"] = {
        "run_id": thread_id,
        "status": "awaiting_approval",
        "language": "en",
    }

    try:
        # 1. Open checkpointer, ensure setup, save state, and close connection completely.
        with open_checkpointer(settings=settings, setup=True) as writer:
            writer.put(
                config,
                checkpoint,
                {"source": "input", "step": 1, "writes": {}},
                {},
            )

        # 2. Open a brand-new checkpointer instance and verify the state survived.
        with open_checkpointer(settings=settings, setup=False) as reader:
            restored = reader.get_tuple(config)
            assert restored is not None
            assert restored.checkpoint["id"] == checkpoint["id"]
            assert restored.checkpoint["channel_values"]["status"] == "awaiting_approval"
            assert restored.metadata["step"] == 1
    finally:
        # Clean up only the test thread's checkpoint rows.
        with psycopg.connect(get_checkpoint_db_uri(settings), autocommit=True) as conn:
            with conn.cursor() as cur:
                for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                    cur.execute(f"DELETE FROM {table} WHERE thread_id = %s", (thread_id,))
