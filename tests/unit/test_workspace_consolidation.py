"""Tests for unified Tender Analysis Workspace navigation, compatibility, and run scoping."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver

from src.agents.supervisor import get_workflow_snapshot
from src.config import Settings
from src.database.models.library_document import LibraryDocument
from src.database.models.run import Run
from src.graph.workflow import compute_thread_id
from src.observability.langfuse_client import get_run_trace_id
from src.services.requirement_service import get_run_for_user
from src.ui.pages.checkpoint_1 import build_redirect_params
from src.ui.pages.run_history import _format_outcome
from src.ui.pages.tender_analysis import resolve_default_workspace_section
from src.ui.workflow_view import build_graph_display_model


def test_navigation_consolidates_workspace_and_hides_legacy_routes() -> None:
    """Verify visible Tender Analysis navigation and hidden legacy redirect routes."""
    app_src = Path("src/ui/app.py").read_text(encoding="utf-8")
    assert "new_run.py" in app_src
    assert "tender_analysis.py" in app_src
    assert "run_history.py" in app_src
    assert 'url_path="checkpoint_1"' in app_src
    assert 'url_path="research_and_estimation"' in app_src
    assert 'visibility="hidden"' in app_src


def test_legacy_route_redirect_preserves_run_id_and_section() -> None:
    """Old /checkpoint_1 and /research_and_estimation links preserve run_id on redirect."""
    rid = str(uuid4())
    cp1_params = build_redirect_params({"run_id": rid}, section="checkpoint_1")
    assert cp1_params == {"section": "checkpoint_1", "run_id": rid}

    p8_params = build_redirect_params({"run_id": rid}, section="research_estimation")
    assert p8_params == {"section": "research_estimation", "run_id": rid}

    no_id = build_redirect_params({}, section="checkpoint_1")
    assert no_id == {"section": "checkpoint_1"}


def test_resolve_default_workspace_section_tracks_workflow_state() -> None:
    """Workspace section defaults to active workflow stage or explicit query param."""
    assert resolve_default_workspace_section(None, None) == "requirements"
    assert resolve_default_workspace_section(None, "checkpoint_1") == "checkpoint_1"

    snap_cp1 = MagicMock(
        is_paused_at_checkpoint_1=True,
        run_status="awaiting_approval",
        current_step="checkpoint_1_pending",
    )
    assert resolve_default_workspace_section(snap_cp1, None) == "checkpoint_1"
    assert (
        resolve_default_workspace_section(snap_cp1, "research_estimation") == "research_estimation"
    )

    snap_p8 = MagicMock(
        is_paused_at_checkpoint_1=False,
        run_status="running",
        current_step="phase_8_completed",
    )
    assert resolve_default_workspace_section(snap_p8, None) == "research_estimation"


def test_get_run_for_user_enforces_owner_isolation() -> None:
    """Users cannot load another user's run via run_id query param."""
    run = Run(
        id=uuid4(),
        created_by="alice@noorisys.com",
        status="awaiting_approval",
        language="en",
        tender_filename="t.pdf",
        tender_storage_key="tenders/t.pdf",
    )
    sess = MagicMock()
    sess.get.return_value = run

    assert get_run_for_user(sess, run.id, created_by="alice@noorisys.com") is run
    assert get_run_for_user(sess, run.id, created_by="bob@noorisys.com") is None


def test_run_history_outcome_labels_and_snapshot_overview_fields() -> None:
    """Run history outcomes and WorkflowSnapshot overview fields match persisted records."""
    assert _format_outcome("running", "phase_8_completed") == "Research & estimation complete"
    assert _format_outcome("rejected", "checkpoint_1_rejected") == "Rejected at Checkpoint 1"
    assert _format_outcome("awaiting_approval", "checkpoint_1_pending") == "Awaiting Checkpoint 1"

    run_id = uuid4()
    tender_id = uuid4()
    tender = LibraryDocument(
        id=tender_id,
        title="National Core Banking RFP",
        document_type="tender",
        data_classification="tender_test_data",
        approval_status="approved",
        language="fr",
        original_filename="banking.pdf",
        storage_key="tenders/banking.pdf",
        content_hash="d" * 64,
        file_format="pdf",
        version=1,
        is_latest=True,
    )
    run = Run(
        id=run_id,
        tender_document_id=tender_id,
        status="awaiting_approval",
        current_step="checkpoint_1_pending",
        language="fr",
        tender_filename="banking.pdf",
        tender_storage_key="tenders/banking.pdf",
        requirements_version=1,
        analysis_result={"requirements": [{"id": "REQ-001"}]},
        langgraph_thread_id=compute_thread_id(run_id),
        langfuse_trace_id=get_run_trace_id(run_id),
        started_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    sess = MagicMock()
    sess.get.side_effect = lambda m, pk: (
        run if m is Run else (tender if m is LibraryDocument else None)
    )
    exec_res = MagicMock()
    exec_res.scalar_one_or_none.return_value = None
    exec_res.scalar_one.return_value = Decimal("0.250000")
    sess.execute.return_value = exec_res
    scal_res = MagicMock()
    scal_res.all.return_value = []
    sess.scalars.return_value = scal_res

    snap = get_workflow_snapshot(
        sess,
        run_id=run_id,
        settings=Settings(langfuse_base_url="https://cloud.langfuse.com"),
        checkpointer=MemorySaver(),
    )
    assert snap.tender_name == "National Core Banking RFP"
    assert snap.language == "fr"
    assert snap.remaining_budget_usd == Decimal("2.750000")
    models = {m.node_id: m for m in build_graph_display_model(snap)}
    assert "checkpoint_2" in models
    assert models["checkpoint_2"].status == "not_implemented"
    assert models["writer"].status == "not_implemented"
    assert models["compliance_reviewer"].status == "not_implemented"
