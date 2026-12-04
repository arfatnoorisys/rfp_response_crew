"""Tests for the unified LangGraph workflow, crash recovery, Langfuse URL, and live UI state."""

from __future__ import annotations

import io
import threading
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from pypdf import PdfWriter

from src.agents.analyst import _BatchAnalysisOutput, _BatchRequirementItem
from src.agents.supervisor import (
    get_workflow_snapshot,
    resume_checkpoint_1,
    run_phase5_analysis,
    run_phase8_parallel,
)
from src.config import Settings
from src.database.models.approval import Approval
from src.database.models.business_config import EstimationTemplate, RateCard
from src.database.models.library_document import LibraryDocument
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.graph.workflow import build_rfp_workflow_graph, compute_thread_id
from src.observability.langfuse_client import get_run_trace_id, get_run_trace_url
from src.providers.base import LLMResponse, ProviderTimeoutError, TokenUsage
from src.schemas.estimate import EstimateResult, ModuleEstimate, RoleEffortItem, RoleSummary
from src.schemas.evidence import EvidenceItemSchema, ResearchResult
from src.schemas.requirement import RequirementPriority, RequirementType
from src.services.approval_service import (
    RequirementEdit,
    approve_checkpoint_1,
    update_run_requirements,
)
from src.ui.workflow_view import build_graph_display_model


def _blank_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_unified_harness():
    """Stateful in-memory DB + session_factory for concurrent Researcher/Estimator threads."""
    lock = threading.Lock()
    docs: dict = {}
    runs: dict = {}
    reqs: list[RequirementORM] = []
    approvals: list[Approval] = []
    steps: dict[str, RunStep] = {}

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

    @contextmanager
    def session_factory():
        sess = MagicMock()

        def _get(model, pk):
            with lock:
                if model is LibraryDocument:
                    return docs.get(pk)
                if model is Run:
                    return runs.get(pk)
                return None

        def _add(obj):
            with lock:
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
                    steps[obj.idempotency_key] = obj

        def _execute(stmt):
            text = str(stmt)
            res = MagicMock()
            with lock:
                if "FROM runs" in text:
                    res.scalar_one_or_none.return_value = next(iter(runs.values()), None)
                elif "FROM approvals" in text:
                    res.scalar_one_or_none.return_value = approvals[0] if approvals else None
                else:
                    res.scalar_one_or_none.return_value = None
            return res

        def _scalars(stmt):
            text = str(stmt)
            res = MagicMock()
            with lock:
                if "FROM requirements" in text:
                    res.all.return_value = list(reqs)
                elif "FROM rate_cards" in text:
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
        sess.add.side_effect = _add
        sess.execute.side_effect = _execute
        sess.scalars.side_effect = _scalars
        yield sess

    return session_factory, docs, runs, reqs, approvals, steps, rc, tpl, lock


def test_unified_graph_structure_has_single_dag_and_no_future_placeholders() -> None:
    """Graph compiles with Analyst -> CP1 -> Parallel -> Join and no Writer/Reviewer."""
    noop = lambda state: {}  # noqa: E731
    graph = build_rfp_workflow_graph(
        analyze_and_persist_node=noop,
        verify_resume_node=lambda s, p: {},
        on_approved_node=noop,
        on_rejected_node=noop,
        researcher_node=noop,
        estimator_node=noop,
        join_node=noop,
        checkpointer=MemorySaver(),
    )
    drawable = graph.get_graph()
    node_ids = set(drawable.nodes.keys())
    assert {
        "requirements_analyst",
        "human_checkpoint_1",
        "checkpoint_1_approved",
        "checkpoint_1_rejected",
        "researcher",
        "estimator",
        "join_research_and_estimation",
        "writer",
    }.issubset(node_ids)
    assert "compliance_reviewer" not in node_ids

    edges = {(e.source, e.target) for e in drawable.edges}
    assert ("__start__", "requirements_analyst") in edges
    assert ("requirements_analyst", "human_checkpoint_1") in edges
    assert ("checkpoint_1_approved", "researcher") in edges
    assert ("checkpoint_1_approved", "estimator") in edges
    assert ("researcher", "join_research_and_estimation") in edges
    assert ("estimator", "join_research_and_estimation") in edges
    assert ("join_research_and_estimation", "writer") in edges
    assert ("writer", "__end__") in edges


def test_unified_end_to_end_pause_restart_approve_parallel_and_crash_recovery() -> None:
    """Simulate full lifecycle with restarts and Estimator failure without repeating paid calls."""
    session_factory, docs, runs, reqs, approvals, steps, rc, tpl, lock = _make_unified_harness()
    tender = LibraryDocument(
        id=uuid4(),
        title="Unified Workflow Tender",
        document_type="tender",
        data_classification="tender_test_data",
        approval_status="approved",
        language="en",
        original_filename="tender.pdf",
        storage_key="tenders/unified/tender.pdf",
        content_hash="c" * 64,
        file_format="pdf",
        version=1,
        is_latest=True,
    )
    docs[tender.id] = tender

    storage = MagicMock()
    storage.download_bytes.return_value = _blank_pdf_bytes()
    reader = MagicMock()
    reader.is_encrypted = False
    page = MagicMock()
    page.extract_text.return_value = "Vendor must provide ISO 27001 certification."
    page.images = []
    reader.pages = [page]
    reader.page_labels = []

    batch_out = _BatchAnalysisOutput(
        detected_language="en",
        requirements=[
            _BatchRequirementItem(
                local_id="B0-1",
                text="Vendor must provide ISO 27001 certification.",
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

    saver = MemorySaver()

    @contextmanager
    def _cp(*args, **kwargs):
        yield saver

    def _get_completed(_s, _rid, key):
        with lock:
            st = steps.get(key)
            return st if st is not None and st.status == "completed" else None

    def _reserve(_s, *, run_id, agent_name, step_name, idempotency_key, max_steps=40):
        with lock:
            ex = steps.get(idempotency_key)
            if ex is None:
                ex = RunStep(
                    id=uuid4(),
                    run_id=run_id,
                    agent_name=agent_name,
                    step_name=step_name,
                    status="running",
                    idempotency_key=idempotency_key,
                    attempt_number=1,
                    cost_usd=Decimal("0"),
                    started_at=datetime.now(UTC),
                )
                steps[idempotency_key] = ex
                return ex, False
            if ex.status == "completed":
                return ex, True
            ex.status = "running"
            ex.attempt_number += 1
            return ex, False

    def _record(
        _s, *, run_id, agent_name, step_name, idempotency_key, status, cost_usd=Decimal("0"), **kw
    ):
        with lock:
            ex = steps.get(idempotency_key)
            if ex is None:
                ex = RunStep(
                    id=uuid4(),
                    run_id=run_id,
                    agent_name=agent_name,
                    step_name=step_name,
                    status=status,
                    idempotency_key=idempotency_key,
                    attempt_number=1,
                    cost_usd=cost_usd,
                    started_at=datetime.now(UTC),
                    completed_at=datetime.now(UTC),
                )
                steps[idempotency_key] = ex
            else:
                ex.status = status
                ex.cost_usd = cost_usd
                ex.completed_at = datetime.now(UTC)
            return ex

    # 1. Start run -> Analyst completes -> Graph pauses at Checkpoint 1
    with (
        patch("src.agents.supervisor.open_checkpointer", side_effect=_cp),
        patch("src.agents.supervisor.get_completed_step", side_effect=_get_completed),
        patch("src.agents.supervisor._count_run_steps", return_value=0),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("3.00")),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.001000")),
        patch("src.agents.supervisor.reserve_run_step", side_effect=_reserve),
        patch("src.agents.supervisor.record_step_cost", side_effect=_record),
        patch("src.services.pdf_service.PdfReader", return_value=reader),
        patch("src.services.extraction.PdfReader", return_value=reader),
    ):
        with session_factory() as s:
            p5_out = run_phase5_analysis(
                s,
                storage=storage,
                router=router,
                tender_document_id=tender.id,
                actor="alice@noorisys.com",
            )

    assert p5_out.status == "awaiting_approval"
    assert router.invoke.call_count == 1
    expected_thread = compute_thread_id(p5_out.run_id)
    assert p5_out.thread_id == expected_thread

    # 2. Verify snapshot reflects paused Checkpoint 1 & waiting parallel branches
    with (
        patch("src.services.workflow_snapshot.open_checkpointer", side_effect=_cp),
        patch(
            "src.services.workflow_snapshot.get_run_total_cost", return_value=Decimal("0.001000")
        ),
    ):
        with session_factory() as s:
            snap_paused = get_workflow_snapshot(s, run_id=p5_out.run_id, actor="alice@noorisys.com")
    assert snap_paused.is_paused_at_checkpoint_1 is True
    assert snap_paused.nodes["requirements_analyst"].status == "completed"
    assert snap_paused.nodes["human_checkpoint_1"].status == "paused"
    assert snap_paused.nodes["researcher"].status == "waiting"
    assert snap_paused.nodes["estimator"].status == "waiting"
    assert snap_paused.nodes["writer"].status == "waiting"

    # 3. Edit requirements & approve v2 (simulating app restart using same MemorySaver)
    with session_factory() as s:
        new_ver, changed = update_run_requirements(
            s,
            run_id=p5_out.run_id,
            actor="alice@noorisys.com",
            edits=[
                RequirementEdit(
                    requirement_id="REQ-001",
                    text="Vendor must provide valid ISO 27001 certification.",
                    priority=RequirementPriority.MUST,
                    category="Security",
                    notes="Approved edit",
                )
            ],
        )
        assert changed is True
        assert new_ver == 2
        approve_checkpoint_1(
            s,
            run_id=p5_out.run_id,
            actor="alice@noorisys.com",
            expected_version=2,
        )

    # 4. Resume same thread -> Researcher succeeds (barrier proves concurrency), Estimator fails
    barrier = threading.Barrier(2, timeout=3.0)
    researcher_calls = {"count": 0}
    estimator_calls = {"count": 0}

    def _fake_researcher(*args, **kwargs):
        researcher_calls["count"] += 1
        assert kwargs["expected_requirements_version"] == 2
        barrier.wait()
        return ResearchResult(
            run_id=p5_out.run_id,
            requirements_version=2,
            tender_language="en",
            evidence_items=[
                EvidenceItemSchema(
                    evidence_id="EV-001",
                    run_id=p5_out.run_id,
                    requirements_version=2,
                    related_requirement_ids=["REQ-001"],
                    source_document_id=uuid4(),
                    source_chunk_id=uuid4(),
                    source_document_title="ISO Case Study",
                    source_document_type="case_study",
                    data_classification="production",
                    original_language="en",
                    exact_excerpt="ISO 27001 delivered.",
                    source_location="Section 1",
                    relevance_score=0.91,
                    verification_status="directly_supported",
                    is_synthetic=False,
                )
            ],
            matched_document_count=1,
            production_evidence_count=1,
        )

    def _failing_estimator(*args, **kwargs):
        estimator_calls["count"] += 1
        assert kwargs["expected_requirements_version"] == 2
        barrier.wait()
        raise ProviderTimeoutError("Transient timeout", provider="gemini")

    retrieval_svc = MagicMock()
    with (
        patch("src.agents.supervisor.open_checkpointer", side_effect=_cp),
        patch("src.agents.supervisor.get_completed_step", side_effect=_get_completed),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("2.99")),
        patch("src.agents.supervisor.reserve_run_step", side_effect=_reserve),
        patch("src.agents.supervisor.record_step_cost", side_effect=_record),
        patch("src.agents.supervisor.run_researcher", side_effect=_fake_researcher),
        patch("src.agents.supervisor.run_estimator", side_effect=_failing_estimator),
    ):
        with session_factory() as s:
            res_out = resume_checkpoint_1(
                s,
                run_id=p5_out.run_id,
                decision="approved",
                actor="alice@noorisys.com",
                router=router,
                retrieval_service=retrieval_svc,
                session_factory=session_factory,
            )

    assert res_out.thread_id == expected_thread
    assert researcher_calls["count"] == 1
    assert estimator_calls["count"] == 1
    assert runs[p5_out.run_id].research_status == "completed"
    assert runs[p5_out.run_id].estimation_status == "retry_required"
    assert runs[p5_out.run_id].parallel_execution_status == "partial_completed"
    assert router.invoke.call_count == 1  # Analyst never re-ran

    # 5. Simulate restart & retry on the SAME thread: Researcher skipped, Estimator retries
    def _succeeding_estimator(*args, **kwargs):
        estimator_calls["count"] += 1
        return EstimateResult(
            run_id=p5_out.run_id,
            requirements_version=2,
            tender_language="en",
            rate_card_id=rc.id,
            rate_card_version=rc.version,
            estimation_template_id=tpl.id,
            estimation_template_version=tpl.version,
            modules=[
                ModuleEstimate(
                    module_name="Security Compliance",
                    scope_description="ISO 27001",
                    related_requirement_ids=["REQ-001"],
                    role_efforts=[
                        RoleEffortItem(
                            role="Tech Lead",
                            estimated_hours=Decimal("10.00"),
                            hourly_rate_usd=Decimal("50.00"),
                            cost_usd=Decimal("500.00"),
                        )
                    ],
                    module_hours=Decimal("10.00"),
                    module_subtotal_usd=Decimal("500.00"),
                )
            ],
            role_summary=[
                RoleSummary(
                    role="Tech Lead",
                    total_hours=Decimal("10.00"),
                    hourly_rate_usd=Decimal("50.00"),
                    total_cost_usd=Decimal("500.00"),
                )
            ],
            total_hours=Decimal("10.00"),
            base_cost_usd=Decimal("500.00"),
            contingency_pct=Decimal("10.00"),
            contingency_usd=Decimal("50.00"),
            total_cost_usd=Decimal("550.00"),
        )

    with (
        patch("src.agents.supervisor.open_checkpointer", side_effect=_cp),
        patch("src.agents.supervisor.get_completed_step", side_effect=_get_completed),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("2.99")),
        patch("src.agents.supervisor.reserve_run_step", side_effect=_reserve),
        patch("src.agents.supervisor.record_step_cost", side_effect=_record),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.002000")),
        patch("src.agents.supervisor.run_researcher", side_effect=_fake_researcher),
        patch("src.agents.supervisor.run_estimator", side_effect=_succeeding_estimator),
    ):
        retry_out = run_phase8_parallel(
            run_id=p5_out.run_id,
            router=router,
            retrieval_service=retrieval_svc,
            actor="alice@noorisys.com",
            session_factory=session_factory,
        )

    assert retry_out.thread_id == expected_thread
    assert retry_out.reused_research is True
    assert retry_out.reused_estimate is False
    assert retry_out.research_status == "completed"
    assert retry_out.estimation_status == "completed"
    assert retry_out.parallel_execution_status == "completed"
    assert researcher_calls["count"] == 1  # Never repeated!
    assert estimator_calls["count"] == 2


def test_ui_routes_and_live_graph_display_model() -> None:
    """Verify existing Streamlit routes exist and graph display model reflects actual state."""
    app_src = Path("src/ui/app.py").read_text(encoding="utf-8")
    assert "tender_analysis.py" in app_src
    assert "checkpoint_1.py" in app_src
    assert "research_and_estimation.py" in app_src

    session_factory, _, runs, _, approvals, steps, _, _, _ = _make_unified_harness()
    run_id = uuid4()
    runs[run_id] = Run(
        id=run_id,
        status="running",
        current_step="parallel_retry_required",
        language="en",
        tender_filename="tender.pdf",
        tender_storage_key="tenders/t.pdf",
        requirements_version=2,
        analysis_result={"requirements": [{"id": "REQ-001"}]},
        research_status="completed",
        research_result={"evidence_items": [{"id": "EV-001"}]},
        estimation_status="retry_required",
        estimation_error="Transient timeout",
        parallel_execution_status="partial_completed",
        langgraph_thread_id=compute_thread_id(run_id),
        langfuse_trace_id=get_run_trace_id(run_id),
        updated_at=datetime.now(UTC),
    )
    approvals.append(
        Approval(
            id=uuid4(),
            run_id=run_id,
            checkpoint_type="compliance_matrix",
            status="approved",
            approved_by="alice@noorisys.com",
            requirements_version=2,
            approved_at=datetime.now(UTC),
        )
    )
    settings = Settings(langfuse_base_url="https://cloud.langfuse.com")
    with (
        patch("src.services.workflow_snapshot.get_run_total_cost", return_value=Decimal("0.1234")),
        session_factory() as s,
    ):
        snap = get_workflow_snapshot(
            s,
            run_id=run_id,
            settings=settings,
            checkpointer=MemorySaver(),
        )

    assert snap.trace_url == f"https://cloud.langfuse.com/trace/{get_run_trace_id(run_id)}"
    assert snap.total_cost_usd == Decimal("0.1234")
    models = {m.node_id: m for m in build_graph_display_model(snap)}
    assert models["requirements_analyst"].status == "completed"
    assert models["human_checkpoint_1"].status == "completed"
    assert models["researcher"].status == "completed"
    assert models["estimator"].status == "retry_required"
    assert models["join_research_and_estimation"].status == "retry_required"
    assert models["writer"].status == "waiting"
    assert models["compliance_reviewer"].status == "waiting"


def test_langfuse_trace_url_helper() -> None:
    """Trace URL helper returns deterministic URL when valid and None when unconfigured."""
    run_id = uuid4()
    configured = Settings(langfuse_base_url="https://cloud.langfuse.com/")
    assert get_run_trace_url(run_id, configured) == (
        f"https://cloud.langfuse.com/trace/{get_run_trace_id(run_id)}"
    )
    unconfigured = Settings(langfuse_base_url=None)
    assert get_run_trace_url(run_id, unconfigured) is None
