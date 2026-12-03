"""Unit tests for Phase 8 parallel LangGraph execution, recovery, and Langfuse safety."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import MemorySaver

from src.agents.supervisor import (
    compute_estimation_idempotency_key,
    compute_research_idempotency_key,
    run_phase8_parallel,
)
from src.database.models.approval import Approval
from src.database.models.business_config import EstimationTemplate, RateCard
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.observability.langfuse_client import sanitize_metadata
from src.providers.base import ProviderTimeoutError
from src.schemas.estimate import EstimateResult, ModuleEstimate, RoleEffortItem, RoleSummary
from src.schemas.evidence import EvidenceItemSchema, ResearchResult
from src.services.approval_service import ApprovalRequiredError


def _make_state(status: str = "completed", approval_status: str = "approved"):
    run_id = uuid4()
    run = Run(
        id=run_id,
        status=status,
        current_step="checkpoint_1_approved"
        if approval_status == "approved"
        else "checkpoint_1_pending",
        language="en",
        tender_filename="tender.pdf",
        tender_storage_key="tenders/t.pdf",
        requirements_version=1,
        research_status="pending",
        estimation_status="pending",
        parallel_execution_status="pending",
    )
    approval = (
        Approval(
            id=uuid4(),
            run_id=run_id,
            checkpoint_type="compliance_matrix",
            status=approval_status,
            approved_by="alice@noorisys.com",
            requirements_version=1,
            approved_at=datetime.now(UTC),
        )
        if approval_status
        else None
    )
    rc = RateCard(
        id=uuid4(),
        version=1,
        effective_date=date(2026, 1, 1),
        status="approved",
        is_active=True,
        entries=[{"role": "Tech Lead", "hourly_rate_usd": "45.0", "active": True}],
    )
    tpl = EstimationTemplate(
        id=uuid4(),
        name="Standard",
        version=1,
        is_active=True,
        contingency_pct=Decimal("15.00"),
        items=[],
    )
    steps: dict[str, RunStep] = {}
    lock = threading.Lock()
    return run, approval, rc, tpl, steps, lock


def _make_session_factory(run, approval, rc, tpl, steps, lock):
    @contextmanager
    def _factory():
        sess = MagicMock()
        sess.get.side_effect = lambda model, pk: run if model is Run and pk == run.id else None

        def _execute(stmt):
            res = MagicMock()
            text = str(stmt)
            if "FROM approvals" in text:
                res.scalar_one_or_none.return_value = approval
            else:
                res.scalar_one_or_none.return_value = None
            return res

        def _scalars(stmt):
            res = MagicMock()
            text = str(stmt)
            if "FROM rate_cards" in text:
                res.first.return_value = rc
            elif "FROM estimation_templates" in text:
                res.first.return_value = tpl
            else:
                res.first.return_value = None
                res.all.return_value = []
            return res

        sess.execute.side_effect = _execute
        sess.scalars.side_effect = _scalars
        yield sess

    return _factory


def _sample_research(run_id) -> ResearchResult:
    return ResearchResult(
        run_id=run_id,
        requirements_version=1,
        tender_language="en",
        evidence_items=[
            EvidenceItemSchema(
                evidence_id="EV-001",
                run_id=run_id,
                requirements_version=1,
                related_requirement_ids=["REQ-001"],
                source_document_id=uuid4(),
                source_chunk_id=uuid4(),
                source_document_title="Case Study 1",
                source_document_type="case_study",
                data_classification="production",
                original_language="en",
                exact_excerpt="Verified excerpt.",
                source_location="Section: Overview",
                relevance_score=0.88,
                verification_status="directly_supported",
                is_synthetic=False,
            )
        ],
        matched_document_count=1,
        production_evidence_count=1,
    )


def _sample_estimate(run_id, rc, tpl) -> EstimateResult:
    return EstimateResult(
        run_id=run_id,
        requirements_version=1,
        tender_language="en",
        rate_card_id=rc.id,
        rate_card_version=rc.version,
        estimation_template_id=tpl.id,
        estimation_template_version=tpl.version,
        modules=[
            ModuleEstimate(
                module_name="Core",
                scope_description="Core delivery",
                related_requirement_ids=["REQ-001"],
                role_efforts=[
                    RoleEffortItem(
                        role="Tech Lead",
                        estimated_hours=Decimal("10.00"),
                        hourly_rate_usd=Decimal("45.00"),
                        cost_usd=Decimal("450.00"),
                    )
                ],
                module_hours=Decimal("10.00"),
                module_subtotal_usd=Decimal("450.00"),
            )
        ],
        role_summary=[
            RoleSummary(
                role="Tech Lead",
                total_hours=Decimal("10.00"),
                hourly_rate_usd=Decimal("45.00"),
                total_cost_usd=Decimal("450.00"),
            )
        ],
        total_hours=Decimal("10.00"),
        base_cost_usd=Decimal("450.00"),
        contingency_pct=Decimal("15.00"),
        contingency_usd=Decimal("67.50"),
        total_cost_usd=Decimal("517.50"),
    )


def test_phase8_blocks_unapproved_and_rejected_runs() -> None:
    run, _, rc, tpl, steps, lock = _make_state(status="awaiting_approval", approval_status=None)
    factory = _make_session_factory(run, None, rc, tpl, steps, lock)

    with pytest.raises(ApprovalRequiredError):
        run_phase8_parallel(
            run_id=run.id,
            router=MagicMock(),
            retrieval_service=MagicMock(),
            actor="alice@noorisys.com",
            session_factory=factory,
            checkpointer=MemorySaver(),
        )

    run_rej, rej_app, rc2, tpl2, steps2, lock2 = _make_state(
        status="rejected", approval_status="rejected"
    )
    factory_rej = _make_session_factory(run_rej, rej_app, rc2, tpl2, steps2, lock2)
    with pytest.raises(ApprovalRequiredError):
        run_phase8_parallel(
            run_id=run_rej.id,
            router=MagicMock(),
            retrieval_service=MagicMock(),
            actor="alice@noorisys.com",
            session_factory=factory_rej,
            checkpointer=MemorySaver(),
        )


def test_phase8_executes_researcher_and_estimator_concurrently() -> None:
    """Prove both branches execute simultaneously in the same LangGraph super-step via Barrier."""
    run, approval, rc, tpl, steps, lock = _make_state()
    factory = _make_session_factory(run, approval, rc, tpl, steps, lock)
    barrier = threading.Barrier(2, timeout=2.0)

    def _researcher_impl(*args, **kwargs):
        barrier.wait()
        return _sample_research(run.id)

    def _estimator_impl(*args, **kwargs):
        barrier.wait()
        return _sample_estimate(run.id, rc, tpl)

    def _save_res(s, *, run_id, result):
        run.research_result = result.model_dump(mode="json")

    def _save_est(s, *, run_id, result):
        run.estimation_result = result.model_dump(mode="json")

    with (
        patch("src.agents.supervisor.run_researcher", side_effect=_researcher_impl),
        patch("src.agents.supervisor.run_estimator", side_effect=_estimator_impl),
        patch("src.agents.supervisor.save_research_result", side_effect=_save_res),
        patch("src.agents.supervisor.save_estimate_result", side_effect=_save_est),
        patch("src.agents.supervisor.get_completed_step", return_value=None),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("3.00")),
        patch("src.agents.supervisor.reserve_run_step"),
        patch("src.agents.supervisor.record_step_cost"),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.002000")),
    ):
        outcome = run_phase8_parallel(
            run_id=run.id,
            router=MagicMock(),
            retrieval_service=MagicMock(),
            actor="alice@noorisys.com",
            session_factory=factory,
            checkpointer=MemorySaver(),
        )

    assert outcome.research_status == "completed"
    assert outcome.estimation_status == "completed"
    assert outcome.parallel_execution_status == "completed"
    assert run.current_step == "phase_8_completed"
    assert outcome.research_result is not None
    assert outcome.estimate_result is not None


def test_phase8_recovery_does_not_repeat_completed_branch() -> None:
    """Simulate: Researcher succeeds, Estimator fails -> restart -> only Estimator retries."""
    run, approval, rc, tpl, steps, lock = _make_state()
    factory = _make_session_factory(run, approval, rc, tpl, steps, lock)

    r_key = compute_research_idempotency_key(run_id=run.id, requirements_version=1)
    e_key = compute_estimation_idempotency_key(
        run_id=run.id, requirements_version=1, rate_card_version=1, template_version=1
    )

    calls = {"researcher": 0, "estimator": 0}

    def _researcher_impl(*args, **kwargs):
        calls["researcher"] += 1
        steps[r_key] = RunStep(
            run_id=run.id,
            agent_name="researcher",
            step_name="researcher_evidence",
            status="completed",
            idempotency_key=r_key,
        )
        return _sample_research(run.id)

    def _estimator_impl(*args, **kwargs):
        calls["estimator"] += 1
        if calls["estimator"] == 1:
            raise ProviderTimeoutError("Transient timeout", provider="gemini")
        steps[e_key] = RunStep(
            run_id=run.id,
            agent_name="estimator",
            step_name="estimator_pricing",
            status="completed",
            idempotency_key=e_key,
        )
        return _sample_estimate(run.id, rc, tpl)

    def _get_completed(s, rid, key):
        step = steps.get(key)
        return step if step and step.status == "completed" else None

    def _save_res(s, *, run_id, result):
        run.research_result = result.model_dump(mode="json")

    def _save_est(s, *, run_id, result):
        run.estimation_result = result.model_dump(mode="json")

    with (
        patch("src.agents.supervisor.run_researcher", side_effect=_researcher_impl),
        patch("src.agents.supervisor.run_estimator", side_effect=_estimator_impl),
        patch("src.agents.supervisor.save_research_result", side_effect=_save_res),
        patch("src.agents.supervisor.save_estimate_result", side_effect=_save_est),
        patch("src.agents.supervisor.get_completed_step", side_effect=_get_completed),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("3.00")),
        patch("src.agents.supervisor.reserve_run_step"),
        patch("src.agents.supervisor.record_step_cost"),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.002000")),
    ):
        # Attempt 1: Researcher succeeds, Estimator fails
        first = run_phase8_parallel(
            run_id=run.id,
            router=MagicMock(),
            retrieval_service=MagicMock(),
            actor="alice@noorisys.com",
            session_factory=factory,
            checkpointer=MemorySaver(),
        )
        assert first.research_status == "completed"
        assert first.estimation_status == "retry_required"
        assert first.parallel_execution_status == "partial_completed"
        assert calls == {"researcher": 1, "estimator": 1}

        # Attempt 2 (after simulated restart with fresh MemorySaver): Researcher is NOT re-run
        second = run_phase8_parallel(
            run_id=run.id,
            router=MagicMock(),
            retrieval_service=MagicMock(),
            actor="alice@noorisys.com",
            session_factory=factory,
            checkpointer=MemorySaver(),
        )
        assert second.research_status == "completed"
        assert second.estimation_status == "completed"
        assert second.parallel_execution_status == "completed"
        assert second.reused_research is True
        assert second.reused_estimate is False
        assert calls == {"researcher": 1, "estimator": 2}


def test_langfuse_metadata_sanitization_allows_safe_phase78_fields_and_strips_sensitive() -> None:
    cleaned = sanitize_metadata(
        {
            "evidence_count": 5,
            "module_count": 6,
            "total_hours": 320.0,
            "rate_card_version": 1,
            "estimation_template_version": 1,
            "excerpt": "CONFIDENTIAL CLIENT TEXT",
            "tender_text": "SECRET TENDER",
            "prompt": "SYSTEM PROMPT",
        }
    )
    assert cleaned["evidence_count"] == 5
    assert cleaned["module_count"] == 6
    assert cleaned["total_hours"] == 320.0
    assert "excerpt" not in cleaned
    assert "tender_text" not in cleaned
    assert "prompt" not in cleaned
