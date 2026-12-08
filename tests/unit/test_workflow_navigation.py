"""Unit tests for 6-stage workflow navigation, run isolation, and post-approval matrix revision."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from src.agents.supervisor import NodeExecutionSnapshot, WorkflowSnapshot
from src.database.models.approval import Approval
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.schemas.requirement import RequirementPriority
from src.services.approval_service import (
    ApprovalValidationError,
    RequirementEdit,
    revise_approved_requirements,
)
from src.ui.components.workflow_progress import build_six_stage_progress
from src.ui.sections.requirements_section import has_unsaved_matrix_edits
from src.ui.workflow_navigation import (
    STAGE_ORDER,
    build_navigation_state,
    resolve_active_stage,
)


def _make_snapshot(
    *,
    run_status: str = "running",
    current_step: str | None = "requirements_analyst",
    is_cp1: bool = False,
    is_cp2: bool = False,
    node_overrides: dict[str, str] | None = None,
) -> WorkflowSnapshot:
    overrides = node_overrides or {}
    node_ids = (
        "requirements_analyst",
        "human_checkpoint_1",
        "researcher",
        "estimator",
        "join_research_and_estimation",
        "writer",
        "compliance_reviewer",
        "checkpoint_2",
    )
    nodes = {
        nid: NodeExecutionSnapshot(
            node_id=nid,
            label=nid.replace("_", " ").title(),
            agent_name=nid,
            status=overrides.get(nid, "waiting"),  # type: ignore[arg-type]
        )
        for nid in node_ids
    }
    return WorkflowSnapshot(
        run_id=uuid4(),
        thread_id="thread-nav-test",
        trace_id="trace-nav-test",
        trace_url=None,
        run_status=run_status,
        current_step=current_step,
        workflow_stage=current_step or run_status,
        requirements_version=1,
        total_cost_usd=Decimal("0.40"),
        budget_usd=Decimal("3.00"),
        total_steps=3,
        max_steps=40,
        total_duration_ms=1000,
        graph_next=(),
        is_paused_at_checkpoint_1=is_cp1,
        is_paused_at_checkpoint_2=is_cp2,
        last_updated_at=datetime.now(UTC),
        nodes=nodes,
        tender_name="Test Tender",
        language="en",
        remaining_budget_usd=Decimal("2.60"),
    )


def test_state_rendering_maps_all_six_stages_accurately() -> None:
    """Authoritative WorkflowSnapshot maps to the exact expected stage for all 6 stages."""
    assert resolve_active_stage(None) == "requirements"

    s1 = _make_snapshot(
        run_status="running",
        current_step="requirements_analyst",
        node_overrides={"requirements_analyst": "running"},
    )
    assert resolve_active_stage(s1) == "requirements"

    s2 = _make_snapshot(
        run_status="awaiting_approval",
        current_step="checkpoint_1_pending",
        is_cp1=True,
        node_overrides={"requirements_analyst": "completed", "human_checkpoint_1": "paused"},
    )
    assert resolve_active_stage(s2) == "checkpoint_1"

    s3 = _make_snapshot(
        run_status="running",
        current_step="parallel_research_and_estimation",
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "running",
            "estimator": "running",
        },
    )
    assert resolve_active_stage(s3) == "research_estimation"

    s4 = _make_snapshot(
        run_status="running",
        current_step="writer",
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "completed",
            "estimator": "completed",
            "writer": "running",
        },
    )
    assert resolve_active_stage(s4) == "proposal_draft"

    s5 = _make_snapshot(
        run_status="running",
        current_step="compliance_reviewer",
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "completed",
            "estimator": "completed",
            "writer": "completed",
            "compliance_reviewer": "running",
        },
    )
    assert resolve_active_stage(s5) == "compliance_review"

    s6_pending = _make_snapshot(
        run_status="awaiting_approval",
        current_step="checkpoint_2_pending",
        is_cp2=True,
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "completed",
            "estimator": "completed",
            "writer": "completed",
            "compliance_reviewer": "completed",
            "checkpoint_2": "paused",
        },
    )
    assert resolve_active_stage(s6_pending) == "checkpoint_2_export"

    s6_done = _make_snapshot(
        run_status="completed",
        current_step="proposal_exported",
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "completed",
            "estimator": "completed",
            "writer": "completed",
            "compliance_reviewer": "completed",
            "checkpoint_2": "completed",
        },
    )
    assert resolve_active_stage(s6_done) == "checkpoint_2_export"


def test_navigation_back_next_and_history_for_completed_run() -> None:
    """Completed run allows revisiting all 6 stages via Back, Next, and direct selection."""
    done_snap = _make_snapshot(
        run_status="completed",
        current_step="proposal_exported",
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "completed",
            "estimator": "completed",
            "writer": "completed",
            "compliance_reviewer": "completed",
            "checkpoint_2": "completed",
        },
    )
    prog = build_six_stage_progress(done_snap)

    # Default view is Stage 6
    nav6 = build_navigation_state(done_snap, prog)
    assert nav6.active_stage == "checkpoint_2_export"
    assert nav6.viewing_stage == "checkpoint_2_export"
    assert nav6.accessible_stages == STAGE_ORDER
    assert nav6.can_go_back is True
    assert nav6.back_stage == "compliance_review"
    assert nav6.can_go_next is False
    assert nav6.is_viewing_history is False

    # Direct selection to Stage 1
    nav1 = build_navigation_state(done_snap, prog, requested_stage="requirements")
    assert nav1.viewing_stage == "requirements"
    assert nav1.active_stage == "checkpoint_2_export"
    assert nav1.is_viewing_history is True
    assert nav1.can_go_back is False
    assert nav1.can_go_next is True
    assert nav1.next_stage == "checkpoint_1"

    # Next from Stage 1 -> Stage 2
    nav2 = build_navigation_state(done_snap, prog, requested_stage=nav1.next_stage)
    assert nav2.viewing_stage == "checkpoint_1"
    assert nav2.back_stage == "requirements"
    assert nav2.next_stage == "research_estimation"


def test_run_isolation_prevents_stale_stage_6_on_checkpoint_1_run() -> None:
    """A run at Checkpoint 1 must never display Stage 6 even if requested_stage is stale."""
    cp1_snap = _make_snapshot(
        run_status="awaiting_approval",
        current_step="checkpoint_1_pending",
        is_cp1=True,
        node_overrides={"requirements_analyst": "completed", "human_checkpoint_1": "paused"},
    )
    prog = build_six_stage_progress(cp1_snap)

    # Even if stale URL param requested checkpoint_2_export, it is clamped to checkpoint_1
    nav = build_navigation_state(cp1_snap, prog, requested_stage="checkpoint_2_export")
    assert nav.active_stage == "checkpoint_1"
    assert nav.viewing_stage == "checkpoint_1"
    assert nav.accessible_stages == ("requirements", "checkpoint_1")
    assert nav.can_go_back is True
    assert nav.back_stage == "requirements"
    assert nav.can_go_next is False
    assert nav.next_disabled_reason is not None
    assert "approve" in nav.next_disabled_reason.lower()

    # Switching runs resets viewing stage to the new run's active stage
    nav_switched = build_navigation_state(
        cp1_snap, prog, requested_stage="requirements", run_changed=True
    )
    assert nav_switched.viewing_stage == "checkpoint_1"


def test_workflow_progression_blocks_downstream_until_checkpoints_and_branches_complete() -> None:
    """Checkpoints and running parallel/sequential agents block premature forward navigation."""
    p8_snap = _make_snapshot(
        run_status="running",
        current_step="parallel_research_and_estimation",
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "completed",
            "estimator": "running",
        },
    )
    prog_p8 = build_six_stage_progress(p8_snap)
    nav_p8 = build_navigation_state(p8_snap, prog_p8)
    assert nav_p8.viewing_stage == "research_estimation"
    assert nav_p8.accessible_stages == ("requirements", "checkpoint_1", "research_estimation")
    assert nav_p8.can_go_next is False
    assert nav_p8.can_go_back is True
    assert "researcher and estimator" in (nav_p8.next_disabled_reason or "").lower()

    # Failed Writer blocks Stage 5 and 6 while allowing inspection of 1..4
    failed_w = _make_snapshot(
        run_status="failed",
        current_step="writer_failed",
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "completed",
            "estimator": "completed",
            "writer": "failed",
        },
    )
    prog_fw = build_six_stage_progress(failed_w)
    nav_fw = build_navigation_state(failed_w, prog_fw, requested_stage="checkpoint_2_export")
    assert nav_fw.viewing_stage == "proposal_draft"
    assert nav_fw.accessible_stages == (
        "requirements",
        "checkpoint_1",
        "research_estimation",
        "proposal_draft",
    )
    assert nav_fw.can_go_next is False
    assert prog_fw.stages[4].detail_state == "blocked"
    assert prog_fw.stages[5].detail_state == "blocked"


def test_unsaved_matrix_edits_detection() -> None:
    """has_unsaved_matrix_edits detects edited, added, or deleted rows in session_state."""
    rid = uuid4()
    with patch("src.ui.sections.requirements_section.st.session_state", {}):
        assert has_unsaved_matrix_edits(rid, 1) is False

    with patch(
        "src.ui.sections.requirements_section.st.session_state",
        {f"ws_cp1_editor_{rid}_1": {"edited_rows": {0: {"Notes": "Updated"}}, "added_rows": []}},
    ):
        assert has_unsaved_matrix_edits(rid, 1) is True


def test_revise_approved_requirements_invalidates_downstream_and_preserves_history() -> None:
    """Revising an approved matrix requires confirmation, bumps version, and resets downstream."""
    run_id = uuid4()
    run = Run(
        id=run_id,
        created_by="pm@noorisys.com",
        status="awaiting_approval",
        current_step="checkpoint_2_pending",
        language="en",
        tender_filename="t.pdf",
        tender_storage_key="tenders/t.pdf",
        requirements_version=1,
        research_status="completed",
        research_result={"evidence_items": []},
        estimation_status="completed",
        estimation_result={"modules": []},
        parallel_execution_status="completed",
        writer_status="completed",
        proposal_draft={"version": 1, "sections": []},
        review_status="passed",
        compliance_review={"review_version": 1},
        review_cycles=1,
    )
    req = RequirementORM(
        run_id=run_id,
        requirement_id="REQ-001",
        text="Old requirement text",
        source_page=2,
        priority="must",
        category="Technical",
        status="reviewed",
    )
    cp1_approval = Approval(
        run_id=run_id,
        checkpoint_type="compliance_matrix",
        status="approved",
        approved_by="pm@noorisys.com",
        requirements_version=1,
    )

    sess = MagicMock()
    exec_run = MagicMock()
    exec_run.scalar_one_or_none.return_value = run
    exec_app = MagicMock()
    exec_app.scalar_one_or_none.return_value = cp1_approval
    exec_other = MagicMock()
    sess.execute.side_effect = [exec_run, exec_app, exec_run, exec_app, exec_other]
    scal_res = MagicMock()
    scal_res.all.return_value = [req]
    sess.scalars.return_value = scal_res
    sess.scalar.return_value = None

    edits = [
        RequirementEdit(
            requirement_id="REQ-001",
            text="Updated requirement text",
            priority=RequirementPriority.MUST,
            category="Technical",
            notes="Clarified",
        )
    ]

    with pytest.raises(ApprovalValidationError, match="Explicit confirmation"):
        revise_approved_requirements(
            sess,
            run_id=run_id,
            edits=edits,
            actor="pm@noorisys.com",
            confirm_invalidation=False,
        )

    new_ver, changed = revise_approved_requirements(
        sess,
        run_id=run_id,
        edits=edits,
        actor="pm@noorisys.com",
        confirm_invalidation=True,
    )
    assert changed is True
    assert new_ver == 2
    assert run.requirements_version == 2
    assert run.status == "awaiting_approval"
    assert run.current_step == "checkpoint_1_pending"
    assert run.research_status == "pending"
    assert run.research_result is None
    assert run.estimation_status == "pending"
    assert run.estimation_result is None
    assert run.writer_status == "pending"
    assert run.proposal_draft is None
    assert run.review_status == "pending"
    assert run.compliance_review is None
    assert run.review_cycles == 0
    assert cp1_approval.status == "pending"
    assert cp1_approval.requirements_version is None
