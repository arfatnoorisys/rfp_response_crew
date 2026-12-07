"""Tests for automatic Researcher/Estimator-to-Writer orchestration and join-free UI."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver

from src.agents.supervisor import (
    NodeExecutionSnapshot,
    WorkflowSnapshot,
    resume_checkpoint_1,
    run_phase8_parallel,
)
from src.database.models.approval import Approval
from src.database.models.business_config import EstimationTemplate, RateCard
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.graph.workflow import build_rfp_workflow_graph, compute_thread_id
from src.observability.langfuse_client import get_run_trace_id
from src.providers.base import ProviderTimeoutError
from src.schemas.estimate import EstimateResult, ModuleEstimate, RoleEffortItem, RoleSummary
from src.schemas.evidence import EvidenceItemSchema, ResearchResult
from src.schemas.proposal import (
    PROPOSAL_SECTION_KEYS,
    PROPOSAL_SECTION_TITLES,
    ProposalDraft,
    ProposalSection,
)
from src.ui.components.workflow_progress import build_six_stage_progress
from src.ui.pages.tender_analysis import _UI_SECTION_KEYS
from src.ui.workflow_view import build_graph_display_model


def _make_run_harness():
    lock = threading.Lock()
    run_id = uuid4()
    tender_id = uuid4()
    run = Run(
        id=run_id,
        tender_document_id=tender_id,
        created_by="pm@noorisys.com",
        status="awaiting_approval",
        current_step="checkpoint_1_pending",
        language="en",
        tender_filename="tender.pdf",
        tender_storage_key="tenders/tender.pdf",
        requirements_version=1,
        langgraph_thread_id=compute_thread_id(run_id),
        langfuse_trace_id=get_run_trace_id(run_id),
        research_status="pending",
        estimation_status="pending",
        parallel_execution_status="pending",
    )
    approval = Approval(
        id=uuid4(),
        run_id=run_id,
        checkpoint_type="compliance_matrix",
        status="approved",
        approved_by="pm@noorisys.com",
        approved_at=datetime.now(UTC),
        requirements_version=1,
    )
    rc = RateCard(
        id=uuid4(),
        version=1,
        effective_date=date(2026, 1, 1),
        status="approved",
        is_active=True,
        entries=[{"role": "Tech Lead", "hourly_rate_usd": "50.0", "active": True}],
    )
    tpl = EstimationTemplate(
        id=uuid4(),
        name="Standard",
        version=1,
        is_active=True,
        contingency_pct=Decimal("10.00"),
        items=[],
    )
    steps: dict[str, RunStep] = {}

    @contextmanager
    def session_factory():
        sess = MagicMock()

        def _get(model, pk):
            with lock:
                if model is Run and pk == run_id:
                    return run
                return None

        def _execute(stmt):
            text = str(stmt)
            res = MagicMock()
            with lock:
                if "FROM approvals" in text:
                    res.scalar_one_or_none.return_value = approval
                elif "FROM runs" in text:
                    res.scalar_one_or_none.return_value = run
                else:
                    res.scalar_one_or_none.return_value = None
            return res

        def _scalars(stmt):
            text = str(stmt)
            res = MagicMock()
            with lock:
                if "FROM rate_cards" in text:
                    res.first.return_value = rc
                elif "FROM estimation_templates" in text:
                    res.first.return_value = tpl
                elif "FROM run_steps" in text:
                    res.all.return_value = list(steps.values())
                else:
                    res.first.return_value = None
                    res.all.return_value = []
            return res

        sess.get.side_effect = _get
        sess.execute.side_effect = _execute
        sess.scalars.side_effect = _scalars
        yield sess

    return run, approval, rc, tpl, steps, lock, session_factory


def _sample_research(run_id):
    return ResearchResult(
        run_id=run_id,
        requirements_version=1,
        tender_language="en",
        evidence_items=[
            EvidenceItemSchema(
                run_id=run_id,
                requirements_version=1,
                evidence_id="EV-001",
                source_document_id=uuid4(),
                source_document_title="Gov Portal Case Study",
                source_document_type="case_study",
                original_language="en",
                source_chunk_id=uuid4(),
                source_location="Page 2",
                exact_excerpt="Delivered national portal with SSO.",
                relevance_score=0.92,
                related_requirement_ids=["REQ-001"],
            )
        ],
        matched_document_count=1,
    )


def _sample_estimate(run_id, rc, tpl):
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
                module_name="Core Portal",
                scope_description="Portal & SSO",
                related_requirement_ids=["REQ-001"],
                role_efforts=[
                    RoleEffortItem(
                        role="Tech Lead",
                        estimated_hours=Decimal("20.00"),
                        hourly_rate_usd=Decimal("50.00"),
                        cost_usd=Decimal("1000.00"),
                    )
                ],
                module_hours=Decimal("20.00"),
                module_subtotal_usd=Decimal("1000.00"),
            )
        ],
        role_summary=[
            RoleSummary(
                role="Tech Lead",
                total_hours=Decimal("20.00"),
                hourly_rate_usd=Decimal("50.00"),
                total_cost_usd=Decimal("1000.00"),
            )
        ],
        total_hours=Decimal("20.00"),
        base_cost_usd=Decimal("1000.00"),
        contingency_pct=Decimal("10.00"),
        contingency_usd=Decimal("100.00"),
        total_cost_usd=Decimal("1100.00"),
    )


def _sample_draft(run_id):
    return ProposalDraft(
        run_id=run_id,
        requirements_version=1,
        rate_card_version=1,
        estimation_template_version=1,
        version=1,
        language="en",
        generation_status="completed",
        sections=[
            ProposalSection(
                section_key=key,
                section_order=idx,
                title=PROPOSAL_SECTION_TITLES[key]["en"],
                content=f"{PROPOSAL_SECTION_TITLES[key]['en']} grounded in EV-001 and $1,100.00.",
                language="en",
            )
            for idx, key in enumerate(PROPOSAL_SECTION_KEYS, start=1)
        ],
    )


def _seed_paused_cp1_thread(run: Run, saver: MemorySaver) -> None:
    """Advance a MemorySaver thread through requirements_analyst so it pauses at CP1."""
    graph = build_rfp_workflow_graph(
        analyze_and_persist_node=lambda _s: {
            "requirements_version": 1,
            "requirement_count": 1,
            "workflow_stage": "checkpoint_1",
            "workflow_status": "awaiting_approval",
        },
        verify_resume_node=lambda _s, p: {"checkpoint_1_decision": p["decision"]},
        on_approved_node=lambda _s: {},
        on_rejected_node=lambda _s: {},
        researcher_node=lambda _s: {},
        estimator_node=lambda _s: {},
        join_node=lambda _s: {},
        checkpointer=saver,
    )
    graph.invoke(
        {"run_id": str(run.id), "thread_id": run.langgraph_thread_id, "language": "en"},
        {"configurable": {"thread_id": run.langgraph_thread_id}},
    )


def test_checkpoint_1_approval_runs_parallel_and_starts_writer_automatically() -> None:
    """Approving CP1 runs Researcher + Estimator concurrently and auto-starts Writer."""
    run, _, rc, tpl, steps, lock, factory = _make_run_harness()
    saver = MemorySaver()
    _seed_paused_cp1_thread(run, saver)
    barrier = threading.Barrier(2, timeout=5)
    events: list[str] = []

    res_out = _sample_research(run.id)
    est_out = _sample_estimate(run.id, rc, tpl)
    draft_out = _sample_draft(run.id)

    def _run_researcher(*args, **kwargs):
        barrier.wait()
        with lock:
            events.append("researcher_done")
            run.research_result = res_out.model_dump(mode="json")
        return res_out

    def _run_estimator(*args, **kwargs):
        barrier.wait()
        with lock:
            events.append("estimator_done")
            run.estimation_result = est_out.model_dump(mode="json")
        return est_out

    def _build_writer_input(*args, **kwargs):
        assert run.research_status == "completed"
        assert run.estimation_status == "completed"
        assert run.research_result is not None
        assert run.estimation_result is not None
        m = MagicMock()
        m.requirements_version = 1
        m.estimate_result = est_out
        return m

    def _gen_draft(*args, **kwargs):
        with lock:
            events.append("writer_done")
            run.proposal_draft = draft_out.model_dump(mode="json")
            run.writer_status = "completed"
            run.current_step = "phase_9_completed"
        return draft_out, False

    @contextmanager
    def _cp(*args, **kwargs):
        yield saver

    def _get_completed(_s, _rid, key):
        with lock:
            st = steps.get(key)
            return st if st is not None and st.status == "completed" else None

    def _reserve(_s, *, run_id, agent_name, step_name, idempotency_key, max_steps=40):
        with lock:
            steps[idempotency_key] = RunStep(
                run_id=run_id,
                agent_name=agent_name,
                step_name=step_name,
                status="running",
                idempotency_key=idempotency_key,
            )

    def _record(_s, *, run_id, agent_name, step_name, idempotency_key, status="completed", **kw):
        with lock:
            st = steps.get(idempotency_key)
            if st is not None:
                st.status = status

    with (
        patch("src.agents.supervisor.open_checkpointer", side_effect=_cp),
        patch("src.agents.supervisor.get_completed_step", side_effect=_get_completed),
        patch("src.agents.supervisor.reserve_run_step", side_effect=_reserve),
        patch("src.agents.supervisor.record_step_cost", side_effect=_record),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("2.50")),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.50")),
        patch("src.agents.supervisor.run_researcher", side_effect=_run_researcher),
        patch("src.agents.supervisor.run_estimator", side_effect=_run_estimator),
        patch("src.agents.supervisor.save_research_result"),
        patch("src.agents.supervisor.save_estimate_result"),
        patch("src.agents.supervisor.load_research_result", return_value=res_out),
        patch("src.agents.supervisor.load_estimate_result", return_value=est_out),
        patch("src.agents.supervisor.build_writer_input", side_effect=_build_writer_input),
        patch("src.agents.supervisor.resolve_writer_step_key", return_value=(1, "writer:v1")),
        patch("src.agents.supervisor.load_proposal_draft", return_value=None),
        patch("src.agents.supervisor.generate_proposal_draft", side_effect=_gen_draft),
    ):
        with factory() as s:
            outcome = resume_checkpoint_1(
                s,
                run_id=run.id,
                decision="approved",
                actor="pm@noorisys.com",
                router=MagicMock(),
                retrieval_service=MagicMock(),
                session_factory=factory,
                checkpointer=saver,
            )

    assert "researcher_done" in events
    assert "estimator_done" in events
    assert events[-1] == "writer_done"
    assert outcome.current_step == "phase_9_completed"
    assert run.writer_status == "completed"


def test_branch_failure_and_missing_output_block_writer_then_recover_idempotently() -> None:
    """Failed branch blocks Writer; retry reuses completed branch and auto-starts Writer."""
    run, _, rc, tpl, steps, lock, factory = _make_run_harness()
    saver = MemorySaver()
    _seed_paused_cp1_thread(run, saver)
    res_out = _sample_research(run.id)
    est_out = _sample_estimate(run.id, rc, tpl)
    draft_out = _sample_draft(run.id)
    calls = {"researcher": 0, "estimator": 0, "writer": 0}

    def _run_researcher(*args, **kwargs):
        calls["researcher"] += 1
        run.research_result = res_out.model_dump(mode="json")
        return res_out

    def _failing_estimator(*args, **kwargs):
        calls["estimator"] += 1
        raise ProviderTimeoutError("Timeout", provider="gemini")

    @contextmanager
    def _cp(*args, **kwargs):
        yield saver

    def _get_completed(_s, _rid, key):
        with lock:
            st = steps.get(key)
            return st if st is not None and st.status == "completed" else None

    def _reserve(_s, *, run_id, agent_name, step_name, idempotency_key, max_steps=40):
        with lock:
            steps[idempotency_key] = RunStep(
                run_id=run_id,
                agent_name=agent_name,
                step_name=step_name,
                status="running",
                idempotency_key=idempotency_key,
            )

    def _record(_s, *, run_id, agent_name, step_name, idempotency_key, status="completed", **kw):
        with lock:
            st = steps.get(idempotency_key)
            if st is not None:
                st.status = status

    # 1. Estimator fails -> Writer must NOT start
    with (
        patch("src.agents.supervisor.open_checkpointer", side_effect=_cp),
        patch("src.agents.supervisor.get_completed_step", side_effect=_get_completed),
        patch("src.agents.supervisor.reserve_run_step", side_effect=_reserve),
        patch("src.agents.supervisor.record_step_cost", side_effect=_record),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("2.50")),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.50")),
        patch("src.agents.supervisor.run_researcher", side_effect=_run_researcher),
        patch("src.agents.supervisor.run_estimator", side_effect=_failing_estimator),
        patch("src.agents.supervisor.save_research_result"),
        patch("src.agents.supervisor.generate_proposal_draft") as mock_writer,
    ):
        with factory() as s:
            resume_checkpoint_1(
                s,
                run_id=run.id,
                decision="approved",
                actor="pm@noorisys.com",
                router=MagicMock(),
                retrieval_service=MagicMock(),
                session_factory=factory,
                checkpointer=saver,
            )
    assert mock_writer.call_count == 0
    assert run.parallel_execution_status == "partial_completed"
    assert run.current_step == "parallel_retry_required"
    assert calls["researcher"] == 1

    # 2. Retry incomplete branch with run_writer_after_join=True -> Researcher skipped, Writer runs
    def _succeeding_estimator(*args, **kwargs):
        calls["estimator"] += 1
        run.estimation_result = est_out.model_dump(mode="json")
        return est_out

    def _gen_draft(*args, **kwargs):
        calls["writer"] += 1
        run.proposal_draft = draft_out.model_dump(mode="json")
        run.writer_status = "completed"
        run.current_step = "phase_9_completed"
        return draft_out, False

    with (
        patch("src.agents.supervisor.open_checkpointer", side_effect=_cp),
        patch("src.agents.supervisor.get_completed_step", side_effect=_get_completed),
        patch("src.agents.supervisor.reserve_run_step", side_effect=_reserve),
        patch("src.agents.supervisor.record_step_cost", side_effect=_record),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("2.50")),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.50")),
        patch("src.agents.supervisor.run_researcher", side_effect=_run_researcher),
        patch("src.agents.supervisor.run_estimator", side_effect=_succeeding_estimator),
        patch("src.agents.supervisor.save_research_result"),
        patch("src.agents.supervisor.save_estimate_result"),
        patch("src.agents.supervisor.load_research_result", return_value=res_out),
        patch("src.agents.supervisor.load_estimate_result", return_value=est_out),
        patch(
            "src.agents.supervisor.build_writer_input",
            return_value=MagicMock(requirements_version=1, estimate_result=est_out),
        ),
        patch("src.agents.supervisor.resolve_writer_step_key", return_value=(1, "writer:v1")),
        patch("src.agents.supervisor.load_proposal_draft", return_value=None),
        patch("src.agents.supervisor.generate_proposal_draft", side_effect=_gen_draft),
    ):
        retry_out = run_phase8_parallel(
            run_id=run.id,
            router=MagicMock(),
            retrieval_service=MagicMock(),
            actor="pm@noorisys.com",
            session_factory=factory,
            checkpointer=saver,
            run_writer_after_join=True,
        )
    assert retry_out.reused_research is True
    assert calls["researcher"] == 1
    assert calls["estimator"] == 2
    assert calls["writer"] == 1
    assert run.current_step == "phase_9_completed"


def test_ui_hides_parallel_join_and_groups_research_and_estimation() -> None:
    """User-facing stepper, node list, and section keys omit Parallel Join."""
    assert "join" not in " ".join(_UI_SECTION_KEYS).lower()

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
            label=nid,
            agent_name=nid,
            status="completed"
            if nid in {"requirements_analyst", "human_checkpoint_1"}
            else "waiting",
        )
        for nid in node_ids
    }
    nodes["researcher"] = NodeExecutionSnapshot(
        node_id="researcher", label="Researcher", agent_name="researcher", status="completed"
    )
    nodes["estimator"] = NodeExecutionSnapshot(
        node_id="estimator", label="Estimator", agent_name="estimator", status="running"
    )

    snap = WorkflowSnapshot(
        run_id=uuid4(),
        thread_id="t1",
        trace_id="tr1",
        trace_url=None,
        run_status="running",
        current_step="research_and_estimation",
        workflow_stage="research_and_estimation",
        requirements_version=1,
        total_cost_usd=Decimal("0.20"),
        budget_usd=Decimal("3.00"),
        total_steps=2,
        max_steps=40,
        total_duration_ms=500,
        graph_next=(),
        is_paused_at_checkpoint_1=False,
        last_updated_at=datetime.now(UTC),
        nodes=nodes,
        tender_name="Test Tender",
    )

    prog = build_six_stage_progress(snap)
    assert len(prog.stages) == 6
    assert all("join" not in s.title.lower() for s in prog.stages)
    stage_3 = prog.stages[2]
    assert stage_3.title == "Research & Estimation"
    assert stage_3.state == "current"
    assert stage_3.sub_items == (("Researcher", "Completed"), ("Estimator", "In progress"))

    user_models = {m.node_id for m in build_graph_display_model(snap, include_internal=False)}
    assert "join_research_and_estimation" not in user_models

    diag_models = {m.node_id for m in build_graph_display_model(snap, include_internal=True)}
    assert "join_research_and_estimation" in diag_models


def test_checkpoint_1_auto_continues_through_compliance_to_checkpoint_2() -> None:
    """Approving CP1 with run_compliance_after_writer=True runs through Reviewer to CP2."""
    from contextlib import ExitStack
    from types import SimpleNamespace

    from src.schemas.compliance import ComplianceReview

    run, _, rc, tpl, steps, lock, factory = _make_run_harness()
    saver = MemorySaver()
    _seed_paused_cp1_thread(run, saver)
    res_out = _sample_research(run.id)
    est_out = _sample_estimate(run.id, rc, tpl)
    draft_out = _sample_draft(run.id)
    review_out = ComplianceReview(
        run_id=run.id,
        proposal_version=1,
        requirements_version=1,
        review_version=1,
        correction_cycle=0,
        overall_status="passed",
        requirement_reviews=[],
        claim_reviews=[],
        financial_reviews=[],
    )
    events: list[str] = []

    def _run_researcher(*args, **kwargs):
        with lock:
            events.append("researcher_done")
            run.research_result = res_out.model_dump(mode="json")
            run.research_status = "completed"
        return res_out

    def _run_estimator(*args, **kwargs):
        with lock:
            events.append("estimator_done")
            run.estimation_result = est_out.model_dump(mode="json")
            run.estimation_status = "completed"
        return est_out

    def _gen_draft(*args, **kwargs):
        with lock:
            events.append("writer_done")
            run.proposal_draft = draft_out.model_dump(mode="json")
            run.writer_status = "completed"
            run.current_step = "phase_9_completed"
        return draft_out, False

    def _run_review(*args, **kwargs):
        with lock:
            events.append("reviewer_done")
            run.status = "awaiting_approval"
            run.current_step = "checkpoint_2_pending"
        return review_out, False

    def _build_writer_input(*args, **kwargs):
        return MagicMock(
            requirements_version=1,
            tender_language="en",
            research_result=res_out,
            estimate_result=est_out,
        )

    def _get_completed(_s, _rid, key):
        with lock:
            st = steps.get(key)
            return st if st is not None and st.status == "completed" else None

    def _reserve(_s, *, run_id, agent_name, step_name, idempotency_key, max_steps=40):
        with lock:
            steps[idempotency_key] = RunStep(
                run_id=run_id,
                agent_name=agent_name,
                step_name=step_name,
                status="running",
                idempotency_key=idempotency_key,
            )

    def _record(_s, *, run_id, agent_name, step_name, idempotency_key, status="completed", **kw):
        with lock:
            st = steps.get(idempotency_key)
            if st is not None:
                st.status = status

    patches = [
        patch(
            "src.agents.supervisor.verify_checkpoint_1_approval",
            return_value=SimpleNamespace(requirements_version=1, approved_by="pm@noorisys.com"),
        ),
        patch("src.agents.supervisor.authorize_run_actor", return_value="pm@noorisys.com"),
        patch("src.agents.supervisor.get_completed_step", side_effect=_get_completed),
        patch("src.agents.supervisor.reserve_run_step", side_effect=_reserve),
        patch("src.agents.supervisor.record_step_cost", side_effect=_record),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("2.50")),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.50")),
        patch("src.agents.supervisor.run_researcher", side_effect=_run_researcher),
        patch("src.agents.supervisor.run_estimator", side_effect=_run_estimator),
        patch("src.agents.supervisor.save_research_result"),
        patch("src.agents.supervisor.save_estimate_result"),
        patch("src.agents.supervisor.load_research_result", return_value=res_out),
        patch("src.agents.supervisor.load_estimate_result", return_value=est_out),
        patch("src.agents.supervisor.build_writer_input", side_effect=_build_writer_input),
        patch("src.agents.supervisor.resolve_writer_step_key", return_value=(1, "writer:v1")),
        patch(
            "src.agents.supervisor.load_proposal_draft",
            side_effect=lambda _s, _rid: draft_out if run.writer_status == "completed" else None,
        ),
        patch("src.agents.supervisor.generate_proposal_draft", side_effect=_gen_draft),
        patch("src.agents.supervisor.review_latest_proposal_draft", side_effect=_run_review),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        with factory() as s:
            outcome = resume_checkpoint_1(
                s,
                run_id=run.id,
                decision="approved",
                actor="pm@noorisys.com",
                router=MagicMock(),
                retrieval_service=MagicMock(),
                session_factory=factory,
                checkpointer=saver,
                run_writer_after_join=True,
                run_compliance_after_writer=True,
            )

    assert "researcher_done" in events
    assert "estimator_done" in events
    assert "writer_done" in events
    assert events[-1] == "reviewer_done"
    assert outcome.current_step == "checkpoint_2_pending"
    assert outcome.status == "awaiting_approval"
