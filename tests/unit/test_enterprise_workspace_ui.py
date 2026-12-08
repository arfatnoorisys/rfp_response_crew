"""Functional and unit tests for the redesigned Enterprise Tender Analysis Workspace UI."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from streamlit.testing.v1 import AppTest

from src.agents.supervisor import NodeExecutionSnapshot, WorkflowSnapshot
from src.config import Settings
from src.database.models.requirement import Requirement as RequirementORM
from src.schemas.compliance import (
    ClaimReview,
    ComplianceReview,
    FinancialReview,
    RequirementReview,
)
from src.ui.components.action_panel import resolve_next_action
from src.ui.components.workflow_progress import (
    build_six_stage_progress,
    describe_current_activity,
)
from src.ui.context import (
    format_ui_error,
    get_dev_signed_in_actor,
    has_admin_or_evaluator_access,
    verify_dev_credentials,
)
from src.ui.sections.compliance_section import summarize_compliance
from src.ui.sections.requirements_section import filter_requirements, summarize_requirements

_PAGES_DIR = Path(__file__).resolve().parents[2] / "src" / "ui" / "pages"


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
        thread_id="thread-test",
        trace_id="trace-test",
        trace_url=None,
        run_status=run_status,
        current_step=current_step,
        workflow_stage=current_step or run_status,
        requirements_version=1,
        total_cost_usd=Decimal("0.42"),
        budget_usd=Decimal("3.00"),
        total_steps=3,
        max_steps=40,
        total_duration_ms=1200,
        graph_next=(),
        is_paused_at_checkpoint_1=is_cp1,
        is_paused_at_checkpoint_2=is_cp2,
        last_updated_at=datetime.now(UTC),
        nodes=nodes,
        tender_name="Government Services Portal",
        language="en",
        remaining_budget_usd=Decimal("2.58"),
    )


def test_six_stage_progress_tracks_all_workflow_states() -> None:
    """6-stage business stepper accurately reflects Checkpoint 1, Draft, and CP2 + Delivery."""
    cp1_snap = _make_snapshot(
        run_status="awaiting_approval",
        current_step="checkpoint_1_pending",
        is_cp1=True,
        node_overrides={"requirements_analyst": "completed", "human_checkpoint_1": "paused"},
    )
    prog1 = build_six_stage_progress(cp1_snap)
    assert len(prog1.stages) == 6
    assert prog1.completed_stages == 1
    assert prog1.total_stages == 6
    assert prog1.overall_status_label == "Awaiting Your Approval"
    assert prog1.stages[0].state == "completed"
    assert prog1.stages[1].state == "current"
    assert prog1.stages[2].state == "waiting"

    exported_snap = _make_snapshot(
        run_status="completed",
        current_step="proposal_exported",
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "completed",
            "estimator": "completed",
            "join_research_and_estimation": "completed",
            "writer": "completed",
            "compliance_reviewer": "completed",
            "checkpoint_2": "completed",
        },
    )
    prog_done = build_six_stage_progress(exported_snap)
    assert prog_done.completed_stages == 6
    assert prog_done.total_stages == 6
    assert prog_done.overall_status_label == "Proposal Ready"
    assert prog_done.stages[5].title == "Final Approval & Document Delivery"
    assert prog_done.stages[5].sub_items == (("Approval", "Approved"), ("Document", "Ready"))
    assert all(s.state == "completed" for s in prog_done.stages)


def test_next_action_panel_guides_single_clear_action() -> None:
    """Each workflow state produces one clear, business-readable next action."""
    cp1 = resolve_next_action(
        _make_snapshot(
            run_status="awaiting_approval", current_step="checkpoint_1_pending", is_cp1=True
        )
    )
    assert cp1 is not None
    assert cp1.button_label == "Review Requirements"
    assert cp1.target_section == "checkpoint_1"

    cp2 = resolve_next_action(
        _make_snapshot(
            run_status="awaiting_approval", current_step="checkpoint_2_pending", is_cp2=True
        )
    )
    assert cp2 is not None
    assert cp2.button_label == "Review & Approve Final Proposal"
    assert cp2.target_section == "checkpoint_2_export"

    exported = resolve_next_action(
        _make_snapshot(run_status="completed", current_step="proposal_exported")
    )
    assert exported is not None
    assert exported.button_label == "Go to DOCX Download"

    rejected = resolve_next_action(
        _make_snapshot(run_status="rejected", current_step="checkpoint_1_rejected")
    )
    assert rejected is not None
    assert rejected.severity == "error"
    assert rejected.button_label is None


def test_requirements_filtering_and_summary() -> None:
    """Requirements summary and filter toolbar support search, priority, category, and page."""
    run_id = uuid4()
    reqs = [
        RequirementORM(
            run_id=run_id,
            requirement_id="REQ-001",
            text="System must support SSO authentication.",
            source_page=3,
            priority="must",
            category="Security",
            status="pending",
            clarification_required=False,
        ),
        RequirementORM(
            run_id=run_id,
            requirement_id="REQ-002",
            text="Vendor should provide French user guide.",
            source_page=7,
            priority="should",
            category="Documentation",
            status="reviewed",
            clarification_required=True,
            notes="[SOURCE PAGE FLAG] Check annex",
        ),
    ]
    summary = summarize_requirements(reqs)
    assert summary.total == 2
    assert summary.must == 1
    assert summary.should == 1
    assert summary.clarification == 1
    assert summary.flagged == 1

    assert len(filter_requirements(reqs, search_query="SSO")) == 1
    assert len(filter_requirements(reqs, priority="must")) == 1
    assert len(filter_requirements(reqs, category="Documentation")) == 1
    assert len(filter_requirements(reqs, review_status="reviewed")) == 1
    assert len(filter_requirements(reqs, source_page="3")) == 1


def test_compliance_summary_counts_gaps_and_inconsistencies() -> None:
    """Compliance summary surfaces Must counts, Not Met, Needs Clarification, and claim issues."""
    review = ComplianceReview(
        run_id=uuid4(),
        proposal_version=1,
        requirements_version=1,
        review_version=1,
        overall_status="failed",
        correction_cycle=1,
        requirement_reviews=[
            RequirementReview(
                requirement_id="REQ-001",
                requirement_text="System must support SSO.",
                priority="must",
                approved_status="reviewed",
                coverage_status="covered",
                proposal_sections=["solution"],
            ),
            RequirementReview(
                requirement_id="REQ-002",
                requirement_text="Vendor must provide 99.9% SLA.",
                priority="must",
                approved_status="reviewed",
                coverage_status="not_covered",
                proposal_sections=[],
                gaps=["Missing SLA details"],
            ),
            RequirementReview(
                requirement_id="REQ-003",
                requirement_text="Vendor should provide French guide.",
                priority="should",
                approved_status="pending",
                coverage_status="needs_clarification",
                proposal_sections=["plan"],
            ),
        ],
        claim_reviews=[
            ClaimReview(
                claim_id="CLM-1",
                claim_text="Delivered 10 portals",
                proposal_section="executive_summary",
                verification_status="unsupported",
                explanation="No matching case study.",
            )
        ],
        financial_reviews=[
            FinancialReview(
                field="Total Cost",
                proposal_value="$10,000",
                estimator_value="$12,000",
                status="mismatch",
                explanation="Mismatch with Estimator.",
            )
        ],
    )
    counts = summarize_compliance(review)
    assert counts.total_must == 2
    assert counts.met == 1
    assert counts.not_met == 1
    assert counts.needs_clarification == 1
    assert counts.unsupported_claims == 1
    assert counts.financial_inconsistencies == 1


def test_admin_navigation_hides_admin_from_standard_users() -> None:
    """Standard users do not see Administration; admin/evaluator users do."""
    prod_settings = Settings(
        _env_file=None,
        app_env="production",
        admin_users="admin@noorisys.com",
        evaluator_users="eval@noorisys.com",
    )
    with patch(
        "src.ui.context.st.user", SimpleNamespace(is_logged_in=True, email="pm@noorisys.com")
    ):
        assert has_admin_or_evaluator_access(prod_settings) is False

    with patch(
        "src.ui.context.st.user", SimpleNamespace(is_logged_in=True, email="eval@noorisys.com")
    ):
        assert has_admin_or_evaluator_access(prod_settings) is True


def test_diagnostics_page_blocks_unauthorized_production_user() -> None:
    """System Diagnostics enforces RBAC and blocks standard users in production."""
    prod_settings = Settings(
        _env_file=None,
        app_env="production",
        admin_users="admin@noorisys.com",
    )
    diag_path = _PAGES_DIR / "diagnostics.py"
    with (
        patch("src.ui.context.get_cached_settings", return_value=prod_settings),
        patch(
            "src.ui.context.st.user", SimpleNamespace(is_logged_in=True, email="pm@noorisys.com")
        ),
    ):
        at = AppTest.from_file(diag_path, default_timeout=10).run()
    assert not at.exception
    assert any("not authorized" in e.value.lower() for e in at.error)


def test_workspace_dashboard_renders_cleanly_without_db() -> None:
    """Workspace Dashboard renders cleanly and degrades gracefully when DB is not configured."""
    dev_settings = Settings(_env_file=None, app_env="development", database_url=None)
    dash_path = _PAGES_DIR / "workspace_dashboard.py"
    with (
        patch("src.ui.context.get_cached_settings", return_value=dev_settings),
        patch("src.ui.pages.workspace_dashboard.get_cached_settings", return_value=dev_settings),
        patch("src.ui.pages.workspace_dashboard.is_database_configured", return_value=False),
    ):
        at = AppTest.from_file(dash_path, default_timeout=10).run()
    assert not at.exception
    assert any("Database is not configured" in w.value for w in at.warning)


def test_exported_proposal_overrides_stale_checkpoint_2_pause() -> None:
    """When proposal_exported is recorded, Final Approval and Next Action stay consistent."""
    stale_exported = _make_snapshot(
        run_status="completed",
        current_step="proposal_exported",
        is_cp2=True,
        node_overrides={
            "requirements_analyst": "completed",
            "human_checkpoint_1": "completed",
            "researcher": "completed",
            "estimator": "completed",
            "join_research_and_estimation": "completed",
            "writer": "completed",
            "compliance_reviewer": "completed",
            "checkpoint_2": "paused",
        },
    )
    prog = build_six_stage_progress(stale_exported)
    assert prog.overall_status_label == "Proposal Ready"
    assert prog.completed_stages == 6
    assert prog.total_stages == 6
    assert prog.stages[5].title == "Final Approval & Document Delivery"
    assert prog.stages[5].state == "completed"
    assert prog.stages[5].sub_items == (("Approval", "Approved"), ("Document", "Ready"))
    assert prog.current_stage_label == "Complete"

    action = resolve_next_action(stale_exported)
    assert action is not None
    assert action.severity == "success"
    assert action.button_label == "Go to DOCX Download"


def test_all_workflow_status_render_states() -> None:
    """Verify running, failed, rejected, and export-pending states map cleanly."""
    running = build_six_stage_progress(
        _make_snapshot(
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
    )
    assert running.overall_status_label == "In Progress"
    assert running.current_stage_label == "Proposal Draft"
    assert running.stages[2].sub_items == (
        ("Researcher", "Completed"),
        ("Estimator", "Completed"),
    )

    failed = build_six_stage_progress(
        _make_snapshot(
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
    )
    assert failed.overall_status_label == "Needs Attention"
    assert failed.stages[3].state == "failed"

    export_pending = build_six_stage_progress(
        _make_snapshot(
            run_status="running",
            current_step="checkpoint_2_approved",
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
    )
    assert export_pending.stages[5].state == "current"
    assert export_pending.stages[5].sub_items == (
        ("Approval", "Approved"),
        ("Document", "Generation pending"),
    )
    assert export_pending.current_stage_label == "Final Approval & Document Delivery"
    assert export_pending.overall_status_label == "In Progress"
    export_action = resolve_next_action(
        _make_snapshot(run_status="running", current_step="checkpoint_2_approved")
    )
    assert export_action is not None
    assert export_action.target_section == "checkpoint_2_export"

    rejected_cp2 = build_six_stage_progress(
        _make_snapshot(
            run_status="rejected",
            current_step="checkpoint_2_rejected",
            node_overrides={
                "requirements_analyst": "completed",
                "human_checkpoint_1": "completed",
                "researcher": "completed",
                "estimator": "completed",
                "writer": "completed",
                "compliance_reviewer": "completed",
                "checkpoint_2": "failed",
            },
        )
    )
    assert rejected_cp2.overall_status_label == "Rejected"
    assert rejected_cp2.stages[5].state == "rejected"
    assert rejected_cp2.stages[5].sub_items == (("Approval", "Rejected"), ("Document", "Blocked"))


def test_dev_password_sign_in_respects_env_and_production_guard() -> None:
    """Dev .env sign-in works in development mode and is disabled in production."""
    dev_settings = Settings(
        _env_file=None,
        app_env="development",
        admin_users="admin@noorisys.com",
        dev_auth_email="admin@noorisys.com",
        dev_auth_password="test-dev-password",
    )
    assert verify_dev_credentials("Admin@noorisys.com", "test-dev-password", dev_settings) is True
    assert verify_dev_credentials("admin@noorisys.com", "wrong-pass", dev_settings) is False

    prod_settings = Settings(
        _env_file=None,
        app_env="production",
        admin_users="admin@noorisys.com",
        dev_auth_email="admin@noorisys.com",
        dev_auth_password="test-dev-password",
    )
    assert verify_dev_credentials("admin@noorisys.com", "test-dev-password", prod_settings) is False

    with (
        patch("src.ui.context.st.session_state", {"dev_signed_in_actor": "admin@noorisys.com"}),
        patch("src.ui.context.st.user", SimpleNamespace(is_logged_in=None)),
    ):
        assert get_dev_signed_in_actor(dev_settings) == "admin@noorisys.com"
        assert has_admin_or_evaluator_access(dev_settings) is True
        assert get_dev_signed_in_actor(prod_settings) is None


def test_diagnostics_page_renders_for_authorized_admin_without_db() -> None:
    """System Diagnostics renders AI configuration cleanly for authorized admins."""
    dev_settings = Settings(
        _env_file=None,
        app_env="development",
        database_url=None,
        admin_users="admin@noorisys.com",
        dev_auth_email="admin@noorisys.com",
        dev_auth_password="test-dev-password",
    )
    diag_path = _PAGES_DIR / "diagnostics.py"
    at = AppTest.from_file(diag_path, default_timeout=10)
    at.session_state["dev_signed_in_actor"] = "admin@noorisys.com"
    with (
        patch("src.ui.context.get_cached_settings", return_value=dev_settings),
        patch("src.ui.context.is_database_configured", return_value=False),
        patch("src.ui.context.st.user", SimpleNamespace(is_logged_in=None)),
    ):
        at.run()
    assert not at.exception
    assert any("Primary model:" in c.value for c in at.caption)


def test_compact_activity_descriptions_match_authoritative_state() -> None:
    """Compact summary descriptions reflect actual persisted state across all stages."""
    cp1_snap = _make_snapshot(
        run_status="awaiting_approval",
        current_step="checkpoint_1_pending",
        is_cp1=True,
        node_overrides={"requirements_analyst": "completed", "human_checkpoint_1": "paused"},
    )
    cp1_prog = build_six_stage_progress(cp1_snap)
    assert "approve the compliance matrix" in describe_current_activity(cp1_snap, cp1_prog).lower()

    writer_snap = _make_snapshot(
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
    writer_prog = build_six_stage_progress(writer_snap)
    assert "writer is preparing" in describe_current_activity(writer_snap, writer_prog).lower()

    cp2_snap = _make_snapshot(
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
    cp2_prog = build_six_stage_progress(cp2_snap)
    assert "approve to generate" in describe_current_activity(cp2_snap, cp2_prog).lower()

    exported_snap = _make_snapshot(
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
    exported_prog = build_six_stage_progress(exported_snap)
    assert "ready for download" in describe_current_activity(exported_snap, exported_prog).lower()


def test_format_ui_error_sanitizes_provider_503_and_429() -> None:
    """Transient AI provider errors render clean, actionable messages without raw JSON."""
    from src.providers.base import ProviderNetworkError, ProviderRateLimitError

    err_503 = ProviderNetworkError(
        "Gemini transient network error: 503 UNAVAILABLE. {'error': {'code': 503}}",
        provider="gemini",
    )
    msg_503 = format_ui_error(err_503)
    assert "HTTP 503" in msg_503
    assert "high demand" in msg_503
    assert "{'error'" not in msg_503

    err_429 = ProviderRateLimitError("429 RESOURCE_EXHAUSTED", provider="gemini")
    msg_429 = format_ui_error(err_429)
    assert "HTTP 429" in msg_429
    assert "rate-limited" in msg_429

    err_8s2b = RuntimeError(
        "Can't reconnect until invalid transaction is rolled back. "
        "(Background on this error at: https://sqlalche.me/e/21/8s2b)"
    )
    msg_8s2b = format_ui_error(err_8s2b)
    assert "rolled back" in msg_8s2b
    assert "8s2b" not in msg_8s2b
