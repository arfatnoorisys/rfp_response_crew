"""Integration tests for Phase 6: real PostgresSaver checkpointing and opt-in Langfuse Cloud."""

from __future__ import annotations

import io
import os
from unittest.mock import MagicMock, patch
from uuid import uuid4

import psycopg
import pytest
from pypdf import PdfWriter

from src.agents.analyst import _BatchAnalysisOutput, _BatchRequirementItem
from src.agents.supervisor import resume_checkpoint_1, run_phase5_analysis
from src.config import get_settings
from src.database.checkpoint import get_checkpoint_db_uri, open_checkpointer
from src.database.models.library_document import LibraryDocument
from src.database.models.run import Run
from src.database.session import session_scope
from src.observability.langfuse_client import (
    check_langfuse_status,
    flush_langfuse,
    get_langfuse_client,
    get_run_trace_id,
    observe_run_stage,
    record_checkpoint_event,
    reset_langfuse_client_cache,
)
from src.providers.base import LLMResponse, TokenUsage
from src.schemas.requirement import RequirementPriority, RequirementType
from src.services.approval_service import (
    RequirementEdit,
    approve_checkpoint_1,
    reject_checkpoint_1,
    update_run_requirements,
    verify_checkpoint_1_approval,
)


def _require_database() -> None:
    settings = get_settings()
    if settings.database_url is None or not settings.database_url.get_secret_value().strip():
        pytest.skip("DATABASE_URL is not configured for integration tests.")


def _blank_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_phase6_postgres_checkpoint_survives_restart_and_resumes() -> None:
    """Real Neon PostgresSaver pauses at Checkpoint 1, survives reconnect, and resumes cleanly."""
    _require_database()
    settings = get_settings()

    tender_id = uuid4()
    run_id = None
    thread_id = None

    with session_scope() as session:
        doc = LibraryDocument(
            id=tender_id,
            title="Integration Test Tender",
            document_type="tender",
            data_classification="tender_test_data",
            approval_status="approved",
            language="en",
            original_filename="integration-tender.pdf",
            storage_key=f"tenders/integration/{tender_id}.pdf",
            content_hash=uuid4().hex + uuid4().hex,
            file_format="pdf",
            version=1,
            is_latest=True,
        )
        session.add(doc)

    storage = MagicMock()
    storage.download_bytes.return_value = _blank_pdf_bytes()

    reader = MagicMock()
    reader.is_encrypted = False
    page = MagicMock()
    page.extract_text.return_value = "The bidder must provide 24/7 support."
    page.images = []
    reader.pages = [page]
    reader.page_labels = []

    batch_out = _BatchAnalysisOutput(
        detected_language="en",
        requirements=[
            _BatchRequirementItem(
                local_id="B0-1",
                text="The bidder must provide 24/7 support.",
                source_page=1,
                priority=RequirementPriority.MUST,
                category="SLA",
                requirement_type=RequirementType.OTHER,
            )
        ],
    )
    router = MagicMock()
    router.invoke.return_value = LLMResponse(
        provider="gemini",
        model="gemini-2.5-flash",
        content="{}",
        structured_output=batch_out,
        usage=TokenUsage(input_tokens=80, output_tokens=40, total_tokens=120),
    )

    try:
        with (
            patch("src.services.pdf_service.PdfReader", return_value=reader),
            patch("src.services.extraction.PdfReader", return_value=reader),
        ):
            with session_scope() as session:
                outcome = run_phase5_analysis(
                    session,
                    storage=storage,
                    router=router,
                    tender_document_id=tender_id,
                    actor="integrator@noorisys.com",
                    settings=settings,
                )
                run_id = outcome.run_id
                thread_id = outcome.thread_id

        assert outcome.status == "awaiting_approval"
        assert thread_id is not None
        assert router.invoke.call_count == 1

        # Simulate process restart: open brand-new checkpointer and verify interrupt state exists.
        with open_checkpointer(settings=settings, setup=False) as fresh_cp:
            restored = fresh_cp.get_tuple({"configurable": {"thread_id": thread_id}})
            assert restored is not None

        # Edit requirement, approve, and resume on the exact same thread_id.
        with session_scope() as session:
            new_ver, changed = update_run_requirements(
                session,
                run_id=run_id,
                actor="integrator@noorisys.com",
                edits=[
                    RequirementEdit(
                        requirement_id="REQ-001",
                        text="The bidder must provide 24/7/365 Tier-1 support.",
                        priority=RequirementPriority.MUST,
                        category="SLA & Support",
                        notes="Confirmed during review",
                    )
                ],
            )
            assert changed is True
            assert new_ver == 2

            approve_checkpoint_1(
                session,
                run_id=run_id,
                actor="integrator@noorisys.com",
                comments="Verified in integration test",
                expected_version=2,
            )
            verify_checkpoint_1_approval(session, run_id=run_id, actor="integrator@noorisys.com")
            resumed = resume_checkpoint_1(
                session,
                run_id=run_id,
                decision="approved",
                actor="integrator@noorisys.com",
                settings=settings,
            )

        assert resumed.thread_id == thread_id
        assert resumed.status == "completed"
        assert resumed.current_step == "checkpoint_1_approved"
        assert router.invoke.call_count == 1  # No repeated Analyst LLM call!

        # Also verify rejection path in a second run on the same tender.
        with (
            patch("src.services.pdf_service.PdfReader", return_value=reader),
            patch("src.services.extraction.PdfReader", return_value=reader),
        ):
            with session_scope() as session:
                rej_outcome = run_phase5_analysis(
                    session,
                    storage=storage,
                    router=router,
                    tender_document_id=tender_id,
                    actor="integrator@noorisys.com",
                    settings=settings,
                )
                rej_run_id = rej_outcome.run_id
                rej_thread_id = rej_outcome.thread_id

        with session_scope() as session:
            reject_checkpoint_1(
                session,
                run_id=rej_run_id,
                actor="integrator@noorisys.com",
                reason="Integration rejection test",
            )
            rej_resumed = resume_checkpoint_1(
                session,
                run_id=rej_run_id,
                decision="rejected",
                actor="integrator@noorisys.com",
                settings=settings,
            )
        assert rej_resumed.status == "rejected"
        assert rej_resumed.current_step == "checkpoint_1_rejected"

    finally:
        # Clean up test rows from Neon PostgreSQL and PostgresSaver tables.
        with session_scope() as session:
            run_ids = session.query(Run.id).filter(Run.tender_document_id == tender_id).all()
            for rid in run_ids:
                run_obj = session.get(Run, rid[0])
                if run_obj is not None:
                    session.delete(run_obj)
            doc_obj = session.get(LibraryDocument, tender_id)
            if doc_obj is not None:
                session.delete(doc_obj)

        for tid in [t for t in (thread_id, locals().get("rej_thread_id")) if t]:
            with psycopg.connect(get_checkpoint_db_uri(settings), autocommit=True) as conn:
                with conn.cursor() as cur:
                    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                        cur.execute(f"DELETE FROM {table} WHERE thread_id = %s", (tid,))


@pytest.mark.skipif(
    os.getenv("RUN_LANGFUSE_LIVE_TEST") != "1",
    reason="Opt-in live Langfuse Cloud test; set RUN_LANGFUSE_LIVE_TEST=1 to run.",
)
def test_live_langfuse_cloud_synthetic_trace() -> None:
    """Opt-in integration test verifying auth_check() and a synthetic trace on Langfuse Cloud."""
    reset_langfuse_client_cache()
    settings = get_settings()
    status = check_langfuse_status(settings)
    assert status.configured is True, status.status_message
    assert status.authenticated is True, status.status_message

    client = get_langfuse_client(settings)
    assert client is not None

    synthetic_run_id = uuid4()
    trace_id = get_run_trace_id(synthetic_run_id)
    with observe_run_stage(
        client,
        run_id=synthetic_run_id,
        name="synthetic_phase6_verification",
        as_type="span",
        trace_name=f"synthetic_phase6_test:{synthetic_run_id}",
        metadata={
            "synthetic": True,
            "phase": "phase_6",
            "trace_id": trace_id,
            "tender_text": "THIS_MUST_BE_STRIPPED_BY_SANITIZER",
        },
        tags=["phase6", "synthetic-test"],
    ):
        record_checkpoint_event(
            client,
            run_id=synthetic_run_id,
            event_name="synthetic_checkpoint_1_reached",
            metadata={"synthetic": True, "requirements_version": 1},
        )

    flush_langfuse(client)
