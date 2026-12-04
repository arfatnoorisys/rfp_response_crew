"""Unit tests for the minimal deterministic Supervisor and requirement persistence."""

from __future__ import annotations

import io
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import MemorySaver
from pypdf import PdfWriter

from src.agents.analyst import _BatchAnalysisOutput, _BatchRequirementItem
from src.agents.supervisor import (
    MaxStepsExceededError,
    RunOwnershipError,
    TenderNotFoundError,
    compute_analysis_idempotency_key,
    run_phase5_analysis,
)
from src.database.models.library_document import LibraryDocument
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.providers.base import BudgetExceededError, LLMResponse, ProviderResponseError, TokenUsage
from src.schemas.requirement import RequirementPriority, RequirementType


@pytest.fixture(autouse=True)
def _patch_unit_checkpointer():
    """Provide an isolated in-memory checkpointer for unit tests without PostgreSQL."""
    saver = MemorySaver()

    @contextmanager
    def _fake_open_checkpointer(*args, **kwargs):
        yield saver

    with patch("src.agents.supervisor.open_checkpointer", side_effect=_fake_open_checkpointer):
        yield saver


def _blank_pdf_bytes(num_pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(num_pages):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _fake_tender(doc_id=None, doc_type: str = "tender", lang: str = "en") -> LibraryDocument:
    return LibraryDocument(
        id=doc_id or uuid4(),
        title="Sample Tender",
        document_type=doc_type,
        data_classification="tender_test_data",
        approval_status="approved",
        language=lang,
        original_filename="tender.pdf",
        storage_key=f"tenders/{doc_id}/tender.pdf",
        content_hash="a" * 64,
        file_format="pdf",
        version=1,
        is_latest=True,
    )


def _mock_session_for_run(tender: LibraryDocument | None, existing_run: Run | None = None):
    """Build a lightweight in-memory Session mock supporting get/add/scalar/scalars/flush."""
    session = MagicMock()
    runs: dict = {}
    if existing_run is not None:
        runs[existing_run.id] = existing_run
    steps: list[RunStep] = []
    reqs: list[RequirementORM] = []

    def _get(model, pk):
        if model is LibraryDocument:
            return tender if tender and tender.id == pk else None
        if model is Run:
            return runs.get(pk)
        return None

    def _add(obj):
        if isinstance(obj, Run):
            if obj.id is None:
                obj.id = uuid4()
            runs[obj.id] = obj
        elif isinstance(obj, RunStep):
            steps.append(obj)
        elif isinstance(obj, RequirementORM):
            reqs.append(obj)

    session.get.side_effect = _get
    session.add.side_effect = _add
    session.scalars.return_value.all.return_value = []
    return session, runs, steps, reqs


def test_supervisor_rejects_missing_or_non_tender_document() -> None:
    """Missing tender or benchmark document raises TenderNotFoundError."""
    session, _, _, _ = _mock_session_for_run(None)
    with pytest.raises(TenderNotFoundError):
        run_phase5_analysis(
            session,
            storage=MagicMock(),
            router=MagicMock(),
            tender_document_id=uuid4(),
        )

    ak = _fake_tender(doc_type="answer_key")
    session2, _, _, _ = _mock_session_for_run(ak)
    with pytest.raises(TenderNotFoundError, match="expected 'tender'"):
        run_phase5_analysis(
            session2,
            storage=MagicMock(),
            router=MagicMock(),
            tender_document_id=ak.id,
        )


def test_supervisor_executes_and_persists_new_run() -> None:
    """Supervisor extracts PDF, runs Analyst, persists requirements, and awaits approval."""
    tender = _fake_tender()
    session, runs, _, reqs = _mock_session_for_run(tender)

    storage = MagicMock()
    storage.download_bytes.return_value = _blank_pdf_bytes(1)

    reader = MagicMock()
    reader.is_encrypted = False
    page = MagicMock()
    page.extract_text.return_value = "The vendor must support SSO."
    page.images = []
    reader.pages = [page]
    reader.page_labels = []

    batch_out = _BatchAnalysisOutput(
        detected_language="en",
        requirements=[
            _BatchRequirementItem(
                local_id="B0-1",
                text="The vendor must support SSO.",
                source_page=1,
                priority=RequirementPriority.MUST,
                category="Security",
                requirement_type=RequirementType.SECURITY,
            )
        ],
    )
    router = MagicMock()
    router.invoke.return_value = LLMResponse(
        provider="gemini",
        model="gemini-2.5-flash",
        content="{}",
        structured_output=batch_out,
        usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
    )

    with (
        patch("src.agents.supervisor.get_completed_step", return_value=None),
        patch("src.agents.supervisor._count_run_steps", return_value=0),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("3.000000")),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.000155")),
        patch("src.agents.supervisor.reserve_run_step"),
        patch("src.agents.supervisor.record_step_cost"),
        patch("src.services.pdf_service.PdfReader", return_value=reader),
        patch("src.services.extraction.PdfReader", return_value=reader),
    ):
        outcome = run_phase5_analysis(
            session,
            storage=storage,
            router=router,
            tender_document_id=tender.id,
        )

    assert outcome.reused_persisted_result is False
    assert outcome.status == "awaiting_approval"
    assert len(outcome.analysis_result.requirements) == 1
    assert len(reqs) == 1
    assert reqs[0].priority == "must"
    assert reqs[0].status == "pending"
    assert runs[outcome.run_id].current_step == "checkpoint_1_pending"
    assert runs[outcome.run_id].completed_at is None


def test_supervisor_reuses_persisted_paid_result_without_ai_call() -> None:
    """When completed RunStep and analysis_result exist, Supervisor skips extraction & AI."""
    tender = _fake_tender()
    existing_run = Run(
        id=uuid4(),
        name="Resumed",
        tender_document_id=tender.id,
        status="running",
        language="en",
        tender_filename="tender.pdf",
        tender_storage_key=tender.storage_key,
        analysis_result={
            "run_id": None,
            "tender_document_id": str(tender.id),
            "detected_language": "en",
            "requirements": [
                {
                    "requirement_id": "REQ-001",
                    "text": "Must encrypt data.",
                    "source_page": 1,
                    "priority": "must",
                    "category": "Security",
                    "status": "pending",
                }
            ],
        },
    )
    session, _, _, _ = _mock_session_for_run(tender, existing_run=existing_run)
    router = MagicMock()
    storage = MagicMock()

    with (
        patch("src.agents.supervisor.get_completed_step", return_value=SimpleNamespace(id=uuid4())),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.010000")),
    ):
        outcome = run_phase5_analysis(
            session,
            storage=storage,
            router=router,
            tender_document_id=tender.id,
            run_id=existing_run.id,
        )

    assert outcome.reused_persisted_result is True
    assert outcome.status == "awaiting_approval"
    assert len(outcome.analysis_result.requirements) == 1
    router.invoke.assert_not_called()
    storage.download_bytes.assert_not_called()


def test_supervisor_enforces_max_steps_budget_and_records_provider_failure() -> None:
    """Supervisor enforces 40-step cap, USD 3 budget, and marks run failed on provider error."""
    tender = _fake_tender()
    session, runs, _, _ = _mock_session_for_run(tender)

    with (
        patch("src.agents.supervisor.get_completed_step", return_value=None),
        patch("src.agents.supervisor._count_run_steps", return_value=40),
    ):
        with pytest.raises(MaxStepsExceededError):
            run_phase5_analysis(
                session,
                storage=MagicMock(),
                router=MagicMock(),
                tender_document_id=tender.id,
            )

    session2, runs2, _, _ = _mock_session_for_run(tender)
    with (
        patch("src.agents.supervisor.get_completed_step", return_value=None),
        patch("src.agents.supervisor._count_run_steps", return_value=0),
        patch(
            "src.agents.supervisor.check_run_budget",
            side_effect=BudgetExceededError("Budget reached"),
        ),
    ):
        with pytest.raises(BudgetExceededError):
            run_phase5_analysis(
                session2,
                storage=MagicMock(),
                router=MagicMock(),
                tender_document_id=tender.id,
            )

    # Provider error marks run failed
    session3, runs3, _, _ = _mock_session_for_run(tender)
    storage = MagicMock()
    storage.download_bytes.return_value = _blank_pdf_bytes(1)
    reader = MagicMock()
    reader.is_encrypted = False
    p = MagicMock()
    p.extract_text.return_value = "The vendor must provide audit logs."
    p.images = []
    reader.pages = [p]
    reader.page_labels = []

    router = MagicMock()
    router.invoke.side_effect = ProviderResponseError("Schema mismatch", provider="gemini")

    with (
        patch("src.agents.supervisor.get_completed_step", return_value=None),
        patch("src.agents.supervisor._count_run_steps", return_value=0),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("3.000000")),
        patch("src.agents.supervisor.reserve_run_step"),
        patch("src.agents.supervisor.record_step_cost"),
        patch("src.services.pdf_service.PdfReader", return_value=reader),
        patch("src.services.extraction.PdfReader", return_value=reader),
    ):
        with pytest.raises(ProviderResponseError):
            run_phase5_analysis(
                session3,
                storage=storage,
                router=router,
                tender_document_id=tender.id,
            )
    failed_run = next(iter(runs3.values()))
    assert failed_run.status == "failed"
    assert failed_run.completed_at is not None
    assert "AI provider request failed" in (failed_run.error_message or "")
    assert "Schema mismatch" not in (failed_run.error_message or "")


def test_supervisor_rejects_mismatched_or_unassociated_run_ownership() -> None:
    """Resuming a run with missing or mismatched tender_document_id raises RunOwnershipError."""
    tender_a = _fake_tender()
    tender_b = _fake_tender()

    unassociated_run = Run(
        id=uuid4(),
        tender_document_id=None,
        status="failed",
        language="en",
        tender_filename="a.pdf",
        tender_storage_key="tenders/a.pdf",
    )
    session1, _, _, _ = _mock_session_for_run(tender_a, existing_run=unassociated_run)
    with pytest.raises(RunOwnershipError, match="no associated tender"):
        run_phase5_analysis(
            session1,
            storage=MagicMock(),
            router=MagicMock(),
            tender_document_id=tender_a.id,
            run_id=unassociated_run.id,
        )

    other_run = Run(
        id=uuid4(),
        tender_document_id=tender_b.id,
        status="failed",
        language="en",
        tender_filename="b.pdf",
        tender_storage_key="tenders/b.pdf",
    )
    session2, _, _, _ = _mock_session_for_run(tender_a, existing_run=other_run)
    with pytest.raises(RunOwnershipError, match="different tender"):
        run_phase5_analysis(
            session2,
            storage=MagicMock(),
            router=MagicMock(),
            tender_document_id=tender_a.id,
            run_id=other_run.id,
        )


def test_supervisor_enforces_step_cap_inside_batch_loop() -> None:
    """Exceeding max_steps during batch reservation raises MaxStepsExceededError."""
    tender = _fake_tender()
    session, _, _, _ = _mock_session_for_run(tender)
    storage = MagicMock()
    storage.download_bytes.return_value = _blank_pdf_bytes(1)

    reader = MagicMock()
    reader.is_encrypted = False
    p = MagicMock()
    p.extract_text.return_value = "The vendor must support audit logging."
    p.images = []
    reader.pages = [p]
    reader.page_labels = []

    # First reserve (extract_pdf) succeeds, second reserve (batch 0) hits max_steps.
    reserve_side_effect = [
        (MagicMock(), False),
        ValueError("Run exceeded maximum allowed steps (40)."),
    ]
    router = MagicMock()
    with (
        patch("src.agents.supervisor.get_completed_step", return_value=None),
        patch("src.agents.supervisor._count_run_steps", return_value=39),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("3.000000")),
        patch("src.agents.supervisor.reserve_run_step", side_effect=reserve_side_effect),
        patch("src.agents.supervisor.record_step_cost"),
        patch("src.services.pdf_service.PdfReader", return_value=reader),
        patch("src.services.extraction.PdfReader", return_value=reader),
    ):
        with pytest.raises(MaxStepsExceededError):
            run_phase5_analysis(
                session,
                storage=storage,
                router=router,
                tender_document_id=tender.id,
            )
    router.invoke.assert_not_called()


def test_recovery_after_model_response_before_persistence_avoids_repeat_paid_call() -> None:
    """If persistence fails after batch LLM response, resuming reuses persisted batch step."""
    from src.providers.router import ProviderRouter

    tender = _fake_tender()
    existing_run = Run(
        id=uuid4(),
        tender_document_id=tender.id,
        status="pending",
        language="en",
        tender_filename="tender.pdf",
        tender_storage_key=tender.storage_key,
    )
    session, _, _, _ = _mock_session_for_run(tender, existing_run=existing_run)

    storage = MagicMock()
    storage.download_bytes.return_value = _blank_pdf_bytes(1)
    reader = MagicMock()
    reader.is_encrypted = False
    p = MagicMock()
    p.extract_text.return_value = "The vendor must support SSO."
    p.images = []
    reader.pages = [p]
    reader.page_labels = []

    batch_out = _BatchAnalysisOutput(
        detected_language="en",
        requirements=[
            _BatchRequirementItem(
                local_id="B0-1",
                text="The vendor must support SSO.",
                source_page=1,
                priority=RequirementPriority.MUST,
                category="Security",
                requirement_type=RequirementType.SECURITY,
            )
        ],
    )
    provider = MagicMock()
    provider.provider_name = "gemini"
    provider.generate.return_value = LLMResponse(
        provider="gemini",
        model="gemini-2.5-flash",
        content="{}",
        structured_output=batch_out,
        usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
    )
    router = ProviderRouter(providers={"gemini": provider})

    persisted_steps: dict[str, RunStep] = {}

    def _fake_record_step(sess, *, run_id, agent_name, step_name, idempotency_key, status, **kw):
        step = RunStep(
            run_id=run_id,
            agent_name=agent_name,
            step_name=step_name,
            idempotency_key=idempotency_key,
            status=status,
            model_provider=kw.get("provider"),
            model_name=kw.get("model"),
            cost_usd=kw.get("cost_usd", Decimal("0")),
            output_data=kw.get("output_data"),
        )
        persisted_steps[idempotency_key] = step
        return step

    def _fake_get_completed(sess, run_id, key):
        step = persisted_steps.get(key)
        return step if step is not None and step.status == "completed" else None

    with (
        patch("src.agents.supervisor.get_completed_step", side_effect=_fake_get_completed),
        patch("src.providers.router.get_completed_step", side_effect=_fake_get_completed),
        patch("src.agents.supervisor._count_run_steps", return_value=0),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("3.000000")),
        patch("src.providers.router.reserve_budget_step", return_value=(MagicMock(), False)),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.000155")),
        patch("src.agents.supervisor.reserve_run_step"),
        patch("src.agents.supervisor.record_step_cost", side_effect=_fake_record_step),
        patch("src.providers.router.record_step_cost", side_effect=_fake_record_step),
        patch("src.services.pdf_service.PdfReader", return_value=reader),
        patch("src.services.extraction.PdfReader", return_value=reader),
    ):
        # Attempt 1: model responds, batch step persisted, then save_analysis_result fails.
        with patch(
            "src.agents.supervisor.save_analysis_result",
            side_effect=RuntimeError("DB transient write failure"),
        ):
            with pytest.raises(RuntimeError, match="DB transient write failure"):
                run_phase5_analysis(
                    session,
                    storage=storage,
                    router=router,
                    tender_document_id=tender.id,
                    run_id=existing_run.id,
                )
        assert provider.generate.call_count == 1

        # Attempt 2: resume same run_id; batch step is reused without calling provider.generate.
        outcome = run_phase5_analysis(
            session,
            storage=storage,
            router=router,
            tender_document_id=tender.id,
            run_id=existing_run.id,
        )
        assert provider.generate.call_count == 1
        assert outcome.status == "awaiting_approval"
        assert len(outcome.analysis_result.requirements) == 1


def test_idempotency_key_is_deterministic() -> None:
    """Stable idempotency key changes only when tender, content_hash, or version changes."""
    tid = uuid4()
    k1 = compute_analysis_idempotency_key(tender_document_id=tid, content_hash="abc")
    k2 = compute_analysis_idempotency_key(tender_document_id=tid, content_hash="abc")
    k3 = compute_analysis_idempotency_key(tender_document_id=tid, content_hash="def")
    assert k1 == k2
    assert k1 != k3
