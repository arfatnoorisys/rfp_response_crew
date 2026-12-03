"""Unit tests for Phase 6 LangGraph Checkpoint 1 workflow and ApprovalService."""

from __future__ import annotations

import io
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import MemorySaver
from pypdf import PdfWriter

from src.agents.analyst import _BatchAnalysisOutput, _BatchRequirementItem
from src.agents.supervisor import (
    SupervisorError,
    resume_checkpoint_1,
    run_phase5_analysis,
)
from src.database.models.approval import Approval
from src.database.models.library_document import LibraryDocument
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.providers.base import LLMResponse, TokenUsage
from src.schemas.requirement import RequirementPriority, RequirementType
from src.services.approval_service import (
    ApprovalAuthorizationError,
    ApprovalConflictError,
    ApprovalRequiredError,
    ApprovalValidationError,
    RequirementEdit,
    approve_checkpoint_1,
    reject_checkpoint_1,
    update_run_requirements,
    verify_checkpoint_1_approval,
)


def _blank_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _in_memory_session():
    """Minimal stateful Session mock for Run, Requirement, Approval, RunStep, LibraryDocument."""
    session = MagicMock()
    docs: dict = {}
    runs: dict = {}
    reqs: list[RequirementORM] = []
    approvals: list[Approval] = []
    steps: list[RunStep] = []

    def _get(model, pk):
        if model is LibraryDocument:
            return docs.get(pk)
        if model is Run:
            return runs.get(pk)
        return None

    def _add(obj):
        if isinstance(obj, LibraryDocument):
            if obj.id is None:
                obj.id = uuid4()
            docs[obj.id] = obj
        elif isinstance(obj, Run):
            if obj.id is None:
                obj.id = uuid4()
            if obj.requirements_version is None:
                obj.requirements_version = 1
            runs[obj.id] = obj
        elif isinstance(obj, RequirementORM):
            reqs.append(obj)
        elif isinstance(obj, Approval):
            approvals.append(obj)
        elif isinstance(obj, RunStep):
            steps.append(obj)

    def _execute(stmt):
        text = str(stmt)
        res = MagicMock()
        if "FROM runs" in text:
            # Return the single run if present
            run_obj = next(iter(runs.values()), None)
            res.scalar_one_or_none.return_value = run_obj
            return res
        if "FROM approvals" in text:
            res.scalar_one_or_none.return_value = approvals[0] if approvals else None
            return res
        res.scalar_one_or_none.return_value = None
        return res

    def _scalars(stmt):
        text = str(stmt)
        res = MagicMock()
        if "FROM requirements" in text:
            res.all.return_value = list(reqs)
        else:
            res.all.return_value = []
        return res

    session.get.side_effect = _get
    session.add.side_effect = _add
    session.execute.side_effect = _execute
    session.scalars.side_effect = _scalars
    return session, docs, runs, reqs, approvals, steps


def _setup_tender_and_router():
    tender = LibraryDocument(
        id=uuid4(),
        title="Phase 6 Tender",
        document_type="tender",
        data_classification="tender_test_data",
        approval_status="approved",
        language="en",
        original_filename="tender.pdf",
        storage_key="tenders/test/tender.pdf",
        content_hash="b" * 64,
        file_format="pdf",
        version=1,
        is_latest=True,
    )
    storage = MagicMock()
    storage.download_bytes.return_value = _blank_pdf_bytes()

    reader = MagicMock()
    reader.is_encrypted = False
    page = MagicMock()
    page.extract_text.return_value = "The vendor must provide ISO 27001 certification."
    page.images = []
    reader.pages = [page]
    reader.page_labels = []

    batch_out = _BatchAnalysisOutput(
        detected_language="en",
        requirements=[
            _BatchRequirementItem(
                local_id="B0-1",
                text="The vendor must provide ISO 27001 certification.",
                source_page=1,
                priority=RequirementPriority.MUST,
                category="Compliance",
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
    return tender, storage, reader, router


def test_phase6_e2e_approve_and_resume_preserves_thread_and_skips_analyst() -> None:
    """Full Phase 6 lifecycle: analyze, pause, edit, approve, and resume without re-running LLM."""
    session, docs, runs, reqs, approvals, _ = _in_memory_session()
    tender, storage, reader, router = _setup_tender_and_router()
    docs[tender.id] = tender
    saver = MemorySaver()

    @contextmanager
    def _cp(*args, **kwargs):
        yield saver

    with (
        patch("src.agents.supervisor.open_checkpointer", side_effect=_cp),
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
            actor="alice@noorisys.com",
        )

    assert outcome.status == "awaiting_approval"
    assert outcome.thread_id is not None
    assert router.invoke.call_count == 1
    run = runs[outcome.run_id]
    assert run.langgraph_thread_id == outcome.thread_id

    # Verify graph is actually paused at interrupt
    snapshot = saver.get_tuple({"configurable": {"thread_id": outcome.thread_id}})
    assert snapshot is not None

    # Backend guard blocks downstream execution before approval
    with pytest.raises(ApprovalRequiredError):
        verify_checkpoint_1_approval(session, run_id=run.id, actor="alice@noorisys.com")

    # Edit requirements (preserves source_page=1, bumps version to 2)
    new_ver, changed = update_run_requirements(
        session,
        run_id=run.id,
        actor="alice@noorisys.com",
        edits=[
            RequirementEdit(
                requirement_id="REQ-001",
                text="Vendor must provide valid ISO 27001 certification.",
                priority=RequirementPriority.MUST,
                category="Security & Compliance",
                notes="Verified by Alice",
            )
        ],
    )
    assert changed is True
    assert new_ver == 2
    assert reqs[0].source_page == 1

    # Unauthorized user cannot approve
    with pytest.raises(ApprovalAuthorizationError):
        approve_checkpoint_1(session, run_id=run.id, actor="bob@evil.com")

    # Approve bound to v2
    approval = approve_checkpoint_1(
        session,
        run_id=run.id,
        actor="alice@noorisys.com",
        comments="Approved after edit",
        expected_version=2,
    )
    assert approval.status == "approved"
    assert approval.requirements_version == 2

    # Editing requirements after approval (before graph settlement) invalidates the approval
    new_ver_mid, _ = update_run_requirements(
        session,
        run_id=run.id,
        actor="alice@noorisys.com",
        edits=[
            RequirementEdit(
                requirement_id="REQ-001",
                text="Vendor must provide valid ISO 27001 & SOC2 certification.",
                priority=RequirementPriority.MUST,
                category="Security & Compliance",
                notes="Updated before resume",
            )
        ],
    )
    assert new_ver_mid == 3
    with pytest.raises(ApprovalRequiredError, match="does not have an approved"):
        verify_checkpoint_1_approval(session, run_id=run.id, actor="alice@noorisys.com")

    # Re-approve bound to v3
    approval = approve_checkpoint_1(
        session,
        run_id=run.id,
        actor="alice@noorisys.com",
        comments="Approved v3",
        expected_version=3,
    )
    assert approval.status == "approved"
    assert approval.requirements_version == 3

    # Idempotent repeat approval does not create a second record
    approval_again = approve_checkpoint_1(
        session,
        run_id=run.id,
        actor="alice@noorisys.com",
        expected_version=3,
    )
    assert approval_again is approval
    assert len(approvals) == 1

    # Resume LangGraph using the exact same thread_id
    with patch("src.agents.supervisor.open_checkpointer", side_effect=_cp):
        resumed = resume_checkpoint_1(
            session,
            run_id=run.id,
            decision="approved",
            actor="alice@noorisys.com",
        )

    assert resumed.thread_id == outcome.thread_id
    assert resumed.status == "completed"
    assert resumed.current_step == "checkpoint_1_approved"
    assert resumed.already_settled is False
    # Paid Analyst call was NOT repeated on resume
    assert router.invoke.call_count == 1

    # Duplicate resume is idempotent
    with patch("src.agents.supervisor.open_checkpointer", side_effect=_cp):
        resumed_again = resume_checkpoint_1(
            session,
            run_id=run.id,
            decision="approved",
            actor="alice@noorisys.com",
        )
    assert resumed_again.already_settled is True

    # Editing requirements AFTER settlement is blocked to keep LangGraph thread consistent
    with pytest.raises(ApprovalConflictError, match="already approved and settled"):
        update_run_requirements(
            session,
            run_id=run.id,
            actor="alice@noorisys.com",
            edits=[
                RequirementEdit(
                    requirement_id="REQ-001",
                    text="Vendor must provide ISO 27001 & SOC2.",
                    priority=RequirementPriority.MUST,
                    category="Security & Compliance",
                    notes="Updated post-settlement",
                )
            ],
        )


def test_phase6_rejection_blocks_continuation() -> None:
    """Rejecting at Checkpoint 1 stops the graph and blocks any approval/continuation."""
    session, docs, runs, _, _, _ = _in_memory_session()
    tender, storage, reader, router = _setup_tender_and_router()
    docs[tender.id] = tender
    saver = MemorySaver()

    @contextmanager
    def _cp(*args, **kwargs):
        yield saver

    with (
        patch("src.agents.supervisor.open_checkpointer", side_effect=_cp),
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
            actor="alice@noorisys.com",
        )

    run = runs[outcome.run_id]

    with pytest.raises(ApprovalValidationError):
        reject_checkpoint_1(session, run_id=run.id, actor="alice@noorisys.com", reason="   ")

    rej = reject_checkpoint_1(
        session,
        run_id=run.id,
        actor="alice@noorisys.com",
        reason="Missing annex B requirements.",
    )
    assert rej.status == "rejected"
    assert run.status == "rejected"

    with patch("src.agents.supervisor.open_checkpointer", side_effect=_cp):
        resumed = resume_checkpoint_1(
            session,
            run_id=run.id,
            decision="rejected",
            actor="alice@noorisys.com",
        )
    assert resumed.decision == "rejected"
    assert resumed.status == "rejected"
    assert resumed.current_step == "checkpoint_1_rejected"

    # Cannot approve or resume as approved after rejection
    with pytest.raises(ApprovalConflictError):
        approve_checkpoint_1(session, run_id=run.id, actor="alice@noorisys.com")

    with pytest.raises(ApprovalRequiredError):
        verify_checkpoint_1_approval(session, run_id=run.id, actor="alice@noorisys.com")

    with pytest.raises(SupervisorError, match="rejected"):
        run_phase5_analysis(
            session,
            storage=storage,
            router=router,
            tender_document_id=tender.id,
            run_id=run.id,
            actor="alice@noorisys.com",
        )
