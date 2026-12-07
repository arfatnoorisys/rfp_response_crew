"""Comprehensive unit & workflow tests for Phase 10 (Compliance Reviewer) & Phase 11 (CP2/DOCX)."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from docx import Document
from langgraph.checkpoint.memory import MemorySaver

from src.agents.compliance_reviewer import (
    MAX_CORRECTION_CYCLES,
    ComplianceReviewerError,
    _ComplianceReviewerLLMOutput,
    _LLMClaimEval,
    _LLMRequirementEval,
    _LLMUnsupportedCommitment,
    audit_evidence_and_claims,
    audit_financial_consistency,
    run_compliance_reviewer,
    validate_review_inputs,
)
from src.agents.supervisor import (
    resume_checkpoint_2,
    run_phase10_compliance_review,
)
from src.database.models.business_config import ProposalTemplate
from src.database.models.compliance_review import ComplianceReviewORM
from src.database.models.draft import Draft
from src.database.models.proposal_approval import ProposalApprovalORM
from src.database.models.proposal_export import ProposalExportORM
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.graph.workflow import compute_thread_id
from src.observability.langfuse_client import sanitize_metadata
from src.providers.base import LLMResponse, TokenUsage
from src.schemas.compliance import ComplianceReview
from src.schemas.estimate import EstimateResult, ModuleEstimate, RoleSummary
from src.schemas.evidence import EvidenceItemSchema, ResearchResult
from src.schemas.proposal import (
    PROPOSAL_SECTION_KEYS,
    ClaimReference,
    ComplianceRowSnapshot,
    ProposalDraft,
    ProposalSection,
    WriterRequirementInput,
    get_section_title,
)
from src.services.approval_service import (
    ApprovalAuthorizationError,
    ApprovalRequiredError,
    ApprovalValidationError,
)
from src.services.proposal_approval_service import (
    reject_checkpoint_2,
    verify_checkpoint_2_approval,
)
from src.services.proposal_export_service import (
    ExportValidationError,
    export_approved_proposal,
    get_authorized_export_bytes,
    render_proposal_docx,
)


def _sample_estimate(run_id: UUID, req_ver: int = 1) -> EstimateResult:
    return EstimateResult(
        run_id=run_id,
        requirements_version=req_ver,
        tender_language="en",
        rate_card_id=uuid4(),
        rate_card_version=1,
        estimation_template_id=uuid4(),
        estimation_template_version=1,
        currency="USD",
        modules=[
            ModuleEstimate(
                module_name="Core Platform",
                scope_description="Core platform services",
                module_hours=Decimal("100.00"),
                module_subtotal_usd=Decimal("10000.00"),
            )
        ],
        role_summary=[
            RoleSummary(
                role="Senior Architect",
                total_hours=Decimal("100.00"),
                hourly_rate_usd=Decimal("100.00"),
                total_cost_usd=Decimal("10000.00"),
            )
        ],
        total_hours=Decimal("100.00"),
        base_cost_usd=Decimal("10000.00"),
        contingency_pct=Decimal("10.00"),
        contingency_usd=Decimal("1000.00"),
        total_cost_usd=Decimal("11000.00"),
        assumptions=["Client provides SSO endpoint"],
        exclusions=["Third-party hardware"],
    )


def _sample_research(run_id: UUID, doc_id: UUID, req_ver: int = 1) -> ResearchResult:
    return ResearchResult(
        run_id=run_id,
        requirements_version=req_ver,
        tender_language="en",
        evidence_items=[
            EvidenceItemSchema(
                run_id=run_id,
                requirements_version=req_ver,
                evidence_id="EV-001",
                source_document_id=doc_id,
                source_chunk_id=uuid4(),
                source_document_title="Noorisys Banking Case Study",
                source_document_type="case_study",
                source_location="Page 2",
                original_language="en",
                relevance_score=0.95,
                proposal_section="solution",
                related_requirement_ids=["REQ-001"],
                verification_status="directly_supported",
                exact_excerpt="Noorisys delivered ISO 27001 compliant core banking portal.",
            )
        ],
    )


def _sample_requirements() -> list[WriterRequirementInput]:
    return [
        WriterRequirementInput(
            requirement_id="REQ-001",
            text="System must be ISO 27001 compliant.",
            priority="must",
            category="Security",
            source_page=1,
            status="met",
        ),
        WriterRequirementInput(
            requirement_id="REQ-002",
            text="Solution should support French and English.",
            priority="should",
            category="Localization",
            source_page=2,
            status="partly_met",
        ),
    ]


def _sample_draft(
    run_id: UUID,
    doc_id: UUID,
    *,
    lang: str = "en",
    version: int = 1,
    req_ver: int = 1,
    commercials_override: str | None = None,
) -> ProposalDraft:
    commercials_text = commercials_override or (
        "Commercial summary in USD:\n"
        "Core Platform: 100.00 h | 10,000.00 USD\n"
        "Senior Architect: 100.00 h @ 100.00 USD/h = 10,000.00 USD\n"
        "Total Hours: 100.00 h\n"
        "Base Amount: 10,000.00 USD\n"
        "Contingency (10.00%): 1,000.00 USD\n"
        "Final Total: 11,000.00 USD"
    )
    assumptions_text = (
        "Assumptions:\n- Client provides SSO endpoint\nExclusions:\n- Third-party hardware"
    )
    sections: list[ProposalSection] = []
    for idx, key in enumerate(PROPOSAL_SECTION_KEYS, start=1):
        content = f"Content for {key}."
        claim_refs: list[ClaimReference] = []
        ev_refs: list[str] = []
        req_refs: list[str] = []
        if key == "solution":
            content = "Noorisys delivered ISO 27001 compliant core banking portal."
            ev_refs = ["EV-001"]
            req_refs = ["REQ-001", "REQ-002"]
            claim_refs = [
                ClaimReference(
                    claim_text="Noorisys delivered ISO 27001 compliant core banking portal.",
                    evidence_id="EV-001",
                    source_document_id=doc_id,
                    source_document_title="Noorisys Banking Case Study",
                    source_location="Page 2",
                    supporting_excerpt=(
                        "Noorisys delivered ISO 27001 compliant core banking portal."
                    ),
                )
            ]
        elif key == "commercials":
            content = commercials_text
        elif key == "assumptions":
            content = assumptions_text
        sections.append(
            ProposalSection(
                section_key=key,
                section_order=idx,
                title=get_section_title(key, lang),  # type: ignore[arg-type]
                content=content,
                language=lang,  # type: ignore[arg-type]
                evidence_references=ev_refs,
                requirement_references=req_refs,
                claim_references=claim_refs,
            )
        )
    return ProposalDraft(
        run_id=run_id,
        requirements_version=req_ver,
        language=lang,  # type: ignore[arg-type]
        version=version,
        sections=sections,
        compliance_rows=[
            ComplianceRowSnapshot(
                requirement_id="REQ-001",
                text="System must be ISO 27001 compliant.",
                priority="must",
                source_page=1,
                status="met",
                proposed_response="Fully addressed via ISO 27001 controls.",
                evidence_references=["EV-001"],
            ),
            ComplianceRowSnapshot(
                requirement_id="REQ-002",
                text="Solution should support French and English.",
                priority="should",
                source_page=2,
                status="partly_met",
                proposed_response="Bilingual UI planned.",
                evidence_references=[],
            ),
        ],
        research_requirements_version=req_ver,
        estimate_requirements_version=req_ver,
        rate_card_version=1,
        estimation_template_version=1,
    )


def test_deterministic_financial_and_evidence_validation() -> None:
    """Verify Decimal financial checks and cross-run/missing evidence detection."""
    run_id = uuid4()
    doc_id = uuid4()
    est = _sample_estimate(run_id)
    res = _sample_research(run_id, doc_id)
    valid_draft = _sample_draft(run_id, doc_id)

    fin_ok = audit_financial_consistency(valid_draft, est)
    assert all(f.status == "matched" for f in fin_ok)

    # Altered total / wrong currency / unauthorized discount
    bad_draft = _sample_draft(
        run_id,
        doc_id,
        commercials_override=(
            "EUR pricing with 10% discount:\n"
            "Core Platform: 999.00 h | 99,000.00 EUR\n"
            "Final Total: 50,000.00 EUR"
        ),
    )
    fin_bad = audit_financial_consistency(bad_draft, est)
    statuses = {f.field: f.status for f in fin_bad}
    assert statuses["currency"] == "missing"
    assert statuses["total_cost_usd"] == "mismatch"
    assert statuses["unsupported_discount"] == "mismatch"

    # Cross-run / wrong evidence ID
    other_doc = uuid4()
    bad_ev_draft = valid_draft.model_copy(deep=True)
    bad_ev_draft.sections[2].claim_references[0].source_document_id = other_doc
    bad_ev_draft.sections[2].evidence_references = ["EV-999"]
    claims = audit_evidence_and_claims(bad_ev_draft, res, run_id)
    claim_statuses = [c.verification_status for c in claims]
    assert "cross_run_mismatch" in claim_statuses
    assert "missing_evidence" in claim_statuses


def test_validate_review_inputs_rejects_stale_and_cross_run() -> None:
    run_id = uuid4()
    doc_id = uuid4()
    est = _sample_estimate(run_id, req_ver=2)
    res = _sample_research(run_id, doc_id, req_ver=2)
    draft = _sample_draft(run_id, doc_id, req_ver=1)
    with pytest.raises(ComplianceReviewerError, match="expected approved v2"):
        validate_review_inputs(
            run_id=run_id,
            draft=draft,
            requirements=_sample_requirements(),
            requirements_version=2,
            research=res,
            estimate=est,
        )


def test_compliance_reviewer_preserves_requirements_and_detects_must_gaps() -> None:
    """Ensure every requirement is preserved, contradictions remain visible, and Must gaps fail."""
    run_id = uuid4()
    doc_id = uuid4()
    est = _sample_estimate(run_id)
    res = _sample_research(run_id, doc_id)
    draft = _sample_draft(run_id, doc_id)

    reqs = [
        *_sample_requirements(),
        WriterRequirementInput(
            requirement_id="REQ-003",
            text="Must integrate with legacy mainframe.",
            priority="must",
            source_page=3,
            status="not_met",
        ),
        WriterRequirementInput(
            requirement_id="REQ-004",
            text="Clarify data retention period.",
            priority="should",
            source_page=4,
            status="needs_clarification",
            clarification_required=True,
        ),
    ]

    llm_out = _ComplianceReviewerLLMOutput(
        requirement_evaluations=[
            _LLMRequirementEval(
                requirement_id="REQ-001",
                coverage_status="covered",
                proposal_sections=["solution"],
                explanation="Covered with ISO 27001 evidence.",
            ),
            _LLMRequirementEval(
                requirement_id="REQ-002",
                coverage_status="partially_covered",
                proposal_sections=["solution"],
                explanation="French support only partial.",
            ),
            _LLMRequirementEval(
                requirement_id="REQ-003",
                coverage_status="covered",  # LLM tries to mark not_met as covered; must be blocked!
                proposal_sections=["solution"],
            ),
        ],
        claim_evaluations=[
            _LLMClaimEval(claim_id="CLM-001", supported=True, explanation="Matches excerpt.")
        ],
        unsupported_commitments=[
            _LLMUnsupportedCommitment(
                section_key="team",
                claim_text="Named lead engineer John Doe has 20 years experience.",
                reason="Named personnel not in evidence.",
            )
        ],
        contradictions_acknowledged=False,
        contradiction_notes=["REQ-001 vs REQ-003 not acknowledged."],
    )
    router = MagicMock()
    router.invoke.return_value = LLMResponse(
        provider="gemini",
        model="gemini-2.5-flash",
        content="{}",
        structured_output=llm_out,
        usage=TokenUsage(input_tokens=50, output_tokens=50, total_tokens=100),
    )

    review = run_compliance_reviewer(
        run_id=run_id,
        draft=draft,
        requirements=reqs,
        requirements_version=1,
        research=res,
        estimate=est,
        router=router,
        correction_cycle=0,
        contradictions=["REQ-001 vs REQ-003"],
    )
    assert review.overall_status == "failed"
    assert len(review.requirement_reviews) == 4
    by_id = {r.requirement_id: r for r in review.requirement_reviews}
    assert by_id["REQ-003"].coverage_status == "not_covered"
    assert by_id["REQ-004"].coverage_status == "needs_clarification"
    assert len(review.correction_requests) >= 1

    # Cycle 2 (after 2 corrections) escalates to needs_human_decision instead of 3rd loop
    review_c2 = run_compliance_reviewer(
        run_id=run_id,
        draft=draft,
        requirements=reqs,
        requirements_version=1,
        research=res,
        estimate=est,
        router=router,
        correction_cycle=MAX_CORRECTION_CYCLES,
    )
    assert review_c2.overall_status == "needs_human_decision"
    assert review_c2.correction_requests == []


def test_docx_export_en_and_fr_and_validation() -> None:
    """Verify EN and FR DOCX generation, 9 sections, tables, branding, and validation."""
    run_id = uuid4()
    doc_id = uuid4()
    est = _sample_estimate(run_id)
    tmpl = ProposalTemplate(
        id=uuid4(),
        name="Noorisys Standard RFP Proposal Template",
        version=1,
        is_active=True,
        sections=[get_section_title(k, "en") for k in PROPOSAL_SECTION_KEYS],
    )
    approval = MagicMock(
        approval_id=uuid4(),
        actor="alice@noorisys.com",
        proposal_version=1,
        review_version=1,
    )

    for lang in ("en", "fr"):
        draft = _sample_draft(run_id, doc_id, lang=lang)
        raw_bytes = render_proposal_docx(
            draft=draft,
            tender_title="National Core Banking RFP",
            estimate=est,
            template=tmpl,
            approval=approval,
        )
        doc = Document(BytesIO(raw_bytes))
        full_text = "\n".join(p.text for p in doc.paragraphs)
        assert "National Core Banking RFP" in full_text
        for idx, key in enumerate(PROPOSAL_SECTION_KEYS, start=1):
            expected_heading = f"{idx}. {get_section_title(key, lang)}"  # type: ignore[arg-type]
            assert expected_heading in full_text
        # Compliance Matrix + Module table + Role summary table = 3 tables
        assert len(doc.tables) == 3
        all_table_text = "\n".join(
            cell.text for tbl in doc.tables for row in tbl.rows for cell in row.cells
        )
        assert "REQ-001" in all_table_text
        assert "10,000.00 USD" in all_table_text
        assert "11,000.00 USD" in full_text


def test_langgraph_correction_loop_checkpoint_2_resume_and_export() -> None:
    """Full Phase 10+11 LangGraph test: 2 correction cycles max, CP2 interrupt, resume & export."""
    run_id = uuid4()
    doc_id = uuid4()
    tender_id = uuid4()
    est = _sample_estimate(run_id)
    res = _sample_research(run_id, doc_id)
    draft_v1 = _sample_draft(run_id, doc_id, version=1)

    run = Run(
        id=run_id,
        name="Gov Portal RFP",
        tender_document_id=tender_id,
        created_by="alice@noorisys.com",
        status="running",
        language="en",
        tender_filename="gov.pdf",
        tender_storage_key="tenders/gov.pdf",
        requirements_version=1,
        research_status="completed",
        estimation_status="completed",
        parallel_execution_status="completed",
        writer_status="completed",
        proposal_draft=draft_v1.model_dump(mode="json"),
        research_result=res.model_dump(mode="json"),
        estimation_result=est.model_dump(mode="json"),
        langgraph_thread_id=compute_thread_id(run_id),
        langfuse_trace_id="a" * 32,
        review_cycles=0,
    )
    reqs = [
        RequirementORM(
            id=uuid4(),
            run_id=run_id,
            requirement_id="REQ-001",
            text="System must be ISO 27001 compliant.",
            source_page=1,
            priority="must",
            category="Security",
            requirement_type="security",
            status="met",
        )
    ]
    tmpl = ProposalTemplate(
        id=uuid4(),
        name="Noorisys Standard RFP Proposal Template",
        version=1,
        is_active=True,
        sections=[get_section_title(k, "en") for k in PROPOSAL_SECTION_KEYS],
    )

    reviews_store: list[ComplianceReviewORM] = []
    cp2_approvals: list[ProposalApprovalORM] = []
    exports_store: list[ProposalExportORM] = []
    drafts_store: list[Draft] = []
    steps_store: dict[str, RunStep] = {}
    s3_blobs: dict[str, bytes] = {}

    storage = MagicMock()
    storage.upload_bytes.side_effect = lambda k, b, **kw: s3_blobs.__setitem__(k, b)
    storage.download_bytes.side_effect = lambda k, **kw: s3_blobs[k]

    # Mock session wired to in-memory stores
    def _make_session():
        s = MagicMock()
        s.execute.return_value.scalar_one_or_none.return_value = run
        s.scalar.return_value = None
        s.get.side_effect = lambda model, pk: (
            run
            if model is Run and pk == run_id
            else (
                next((e for e in exports_store if e.id == pk), None)
                if model is ProposalExportORM
                else None
            )
        )

        def _add(obj):
            if getattr(obj, "id", None) is None:
                obj.id = uuid4()
            if getattr(obj, "created_at", None) is None:
                obj.created_at = datetime.now(UTC)
            if isinstance(obj, ComplianceReviewORM):
                reviews_store.append(obj)
            elif isinstance(obj, ProposalApprovalORM):
                cp2_approvals.append(obj)
            elif isinstance(obj, ProposalExportORM):
                exports_store.append(obj)
            elif isinstance(obj, Draft):
                drafts_store.append(obj)

        s.add.side_effect = _add
        return s

    @contextmanager
    def _session_factory():
        yield _make_session()

    saver = MemorySaver()

    # Cycle 0 fails -> Writer v2 -> Cycle 1 passes!
    fail_out = _ComplianceReviewerLLMOutput(
        requirement_evaluations=[
            _LLMRequirementEval(
                requirement_id="REQ-001",
                coverage_status="not_covered",
                proposal_sections=["solution"],
                explanation="Missing ISO 27001 details.",
            )
        ],
        claim_evaluations=[_LLMClaimEval(claim_id="CLM-001", supported=True)],
    )
    pass_out = _ComplianceReviewerLLMOutput(
        requirement_evaluations=[
            _LLMRequirementEval(
                requirement_id="REQ-001",
                coverage_status="covered",
                proposal_sections=["solution"],
                explanation="Substantively covered.",
            )
        ],
        claim_evaluations=[_LLMClaimEval(claim_id="CLM-001", supported=True)],
    )
    router = MagicMock()
    router.invoke.side_effect = [
        LLMResponse(
            provider="gemini",
            model="gemini-2.5-flash",
            content="{}",
            structured_output=fail_out,
            usage=TokenUsage(input_tokens=10, output_tokens=10, total_tokens=20),
        ),
        LLMResponse(
            provider="gemini",
            model="gemini-2.5-flash",
            content="{}",
            structured_output=pass_out,
            usage=TokenUsage(input_tokens=10, output_tokens=10, total_tokens=20),
        ),
    ]

    def _fake_generate(session, *, run_id, router, prevalidated_input=None, **kw):
        v2 = _sample_draft(run_id, doc_id, version=2)
        run.proposal_draft = v2.model_dump(mode="json")
        return v2, False

    def _load_rev(session, rid, version=None):
        if not reviews_store:
            return None
        latest = sorted(reviews_store, key=lambda r: r.review_version, reverse=True)[0]
        return ComplianceReview.model_validate(latest.review_payload)

    def _get_cp2(session, rid):
        active = [a for a in cp2_approvals if a.is_active]
        if not active:
            return None
        from src.services.proposal_approval_service import _to_record

        return _to_record(active[-1])

    def _fake_reserve(_s, *, run_id, agent_name, step_name, idempotency_key, max_steps=40):
        return (
            RunStep(
                id=uuid4(),
                run_id=run_id,
                agent_name=agent_name,
                step_name=step_name,
                status="running",
                idempotency_key=idempotency_key,
                attempt_number=1,
                cost_usd=Decimal("0"),
            ),
            False,
        )

    def _fake_record(
        _s, *, run_id, agent_name, step_name, idempotency_key, status, cost_usd=Decimal("0"), **kw
    ):
        steps_store[idempotency_key] = RunStep(
            id=uuid4(),
            run_id=run_id,
            agent_name=agent_name,
            step_name=step_name,
            status=status,
            idempotency_key=idempotency_key,
            attempt_number=1,
            cost_usd=cost_usd,
        )

    from src.services.proposal_export_service import _to_export_record

    patches = [
        patch(
            "src.services.approval_service.load_approved_run_context",
            return_value=(run, 1, reqs),
        ),
        patch(
            "src.services.compliance_service.load_approved_run_context",
            return_value=(run, 1, reqs),
        ),
        patch(
            "src.services.proposal_service.load_approved_run_context",
            return_value=(run, 1, reqs),
        ),
        patch("src.services.compliance_service.load_research_result", return_value=res),
        patch("src.services.compliance_service.load_estimate_result", return_value=est),
        patch("src.services.proposal_service.load_research_result", return_value=res),
        patch("src.services.proposal_service.load_estimate_result", return_value=est),
        patch("src.services.proposal_approval_service.load_research_result", return_value=res),
        patch("src.services.proposal_approval_service.load_estimate_result", return_value=est),
        patch("src.services.compliance_service.load_compliance_review", side_effect=_load_rev),
        patch(
            "src.services.proposal_approval_service.load_compliance_review",
            side_effect=_load_rev,
        ),
        patch(
            "src.services.compliance_service.get_next_review_version",
            side_effect=lambda _s, _r: len(reviews_store) + 1,
        ),
        patch("src.agents.supervisor.load_compliance_review", side_effect=_load_rev),
        patch("src.agents.supervisor.generate_proposal_draft", side_effect=_fake_generate),
        patch("src.agents.supervisor.check_run_budget", return_value=Decimal("3.00")),
        patch("src.agents.supervisor.get_run_total_cost", return_value=Decimal("0.01")),
        patch(
            "src.agents.supervisor.get_completed_step",
            side_effect=lambda _s, _r, k: steps_store.get(k),
        ),
        patch("src.agents.supervisor.reserve_run_step", side_effect=_fake_reserve),
        patch("src.agents.supervisor.record_step_cost", side_effect=_fake_record),
        patch(
            "src.services.proposal_approval_service.get_active_proposal_approval",
            side_effect=_get_cp2,
        ),
        patch("src.services.workflow_snapshot.get_active_proposal_approval", side_effect=_get_cp2),
        patch(
            "src.services.proposal_approval_service.invalidate_proposal_approvals",
            side_effect=lambda _s, *, run_id, reason="": [
                setattr(a, "is_active", False) for a in cp2_approvals
            ],
        ),
        patch(
            "src.services.proposal_export_service._get_active_proposal_template",
            return_value=tmpl,
        ),
        patch(
            "src.services.proposal_export_service.list_proposal_exports",
            side_effect=lambda _s, _r: [],
        ),
        patch(
            "src.services.workflow_snapshot.list_proposal_exports",
            side_effect=lambda _s, _r: [_to_export_record(e) for e in exports_store],
        ),
        patch(
            "src.agents.supervisor.list_proposal_exports",
            side_effect=lambda _s, _r: [_to_export_record(e) for e in exports_store],
        ),
    ]

    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        # 1. Run Phase 10: fails cycle 0 -> Writer v2 -> passes cycle 1 -> pauses at CP2!
        p10 = run_phase10_compliance_review(
            run_id=run_id,
            router=router,
            actor="alice@noorisys.com",
            session_factory=_session_factory,
            checkpointer=saver,
        )
        assert p10.review_status == "passed"
        assert p10.correction_cycles == 1
        assert p10.is_paused_at_checkpoint_2 is True
        assert len(reviews_store) == 2

        # 2. Unauthorized user cannot approve Checkpoint 2
        with pytest.raises(ApprovalAuthorizationError):
            resume_checkpoint_2(
                run_id=run_id,
                decision="approved",
                actor="mallory@evil.com",
                storage=storage,
                session_factory=_session_factory,
                checkpointer=saver,
            )

        # 3. Authorized user approves -> graph resumes -> DOCX exported!
        cp2_res = resume_checkpoint_2(
            run_id=run_id,
            decision="approved",
            actor="alice@noorisys.com",
            comments="Approved for submission.",
            expected_proposal_version=2,
            expected_review_version=2,
            storage=storage,
            session_factory=_session_factory,
            checkpointer=saver,
        )
        assert cp2_res.decision == "approved"
        assert cp2_res.status == "completed"
        assert cp2_res.current_step == "proposal_exported"
        assert cp2_res.export_record is not None
        assert cp2_res.export_record.storage_key in s3_blobs

        # 4. Authorized download returns valid DOCX bytes
        with _session_factory() as s:
            rec, dl = get_authorized_export_bytes(
                s,
                run_id=run_id,
                export_id=cp2_res.export_record.export_id,
                storage=storage,
                actor="alice@noorisys.com",
            )
            assert len(dl) == rec.file_size_bytes
            doc = Document(BytesIO(dl))
            assert len(doc.tables) >= 2


def test_langfuse_sanitizes_phase10_11_metadata() -> None:
    """Ensure Phase 10/11 metadata keys pass while sensitive payloads are stripped."""
    cleaned = sanitize_metadata(
        {
            "review_status": "passed",
            "review_version": 2,
            "correction_cycle": 1,
            "export_status": "completed",
            "file_size_bytes": 12345,
            "proposal_content": "CONFIDENTIAL",
            "tender_text": "SECRET RFP",
        }
    )
    assert cleaned["review_status"] == "passed"
    assert cleaned["export_status"] == "completed"
    assert "proposal_content" not in cleaned
    assert "tender_text" not in cleaned


def test_checkpoint_2_guards_rejection_stale_approval_and_missing_template() -> None:
    """Verify rejection requires reason, stale approvals block export, and template guard."""
    run_id = uuid4()
    doc_id = uuid4()
    draft_v1 = _sample_draft(run_id, doc_id, version=1)
    review_v1 = ComplianceReview(
        run_id=run_id,
        proposal_version=1,
        review_version=1,
        requirements_version=1,
        overall_status="passed",
    )
    run = Run(
        id=run_id,
        created_by="alice@noorisys.com",
        status="awaiting_approval",
        language="en",
        tender_filename="t.pdf",
        tender_storage_key="tenders/t.pdf",
        requirements_version=1,
        proposal_draft=draft_v1.model_dump(mode="json"),
        compliance_review=review_v1.model_dump(mode="json"),
    )
    s = MagicMock()
    s.get.return_value = run
    exec_res = MagicMock()
    exec_res.scalar_one_or_none.return_value = run
    s.execute.return_value = exec_res

    with pytest.raises(ApprovalValidationError, match="reason is required"):
        reject_checkpoint_2(s, run_id=run_id, actor="alice@noorisys.com", reason="   ")

    # Missing template prevents export
    valid_approval = MagicMock(
        approval_id=uuid4(),
        run_id=run_id,
        proposal_version=1,
        review_version=1,
        requirements_version=1,
        research_requirements_version=1,
        estimate_requirements_version=1,
        decision="approved",
        actor="alice@noorisys.com",
        is_active=True,
    )
    from src.services.proposal_approval_service import VerifiedCheckpoint2Context

    ctx = VerifiedCheckpoint2Context(
        approval=valid_approval,
        run=run,
        draft=draft_v1,
        review=review_v1,
        estimate=None,
    )
    with (
        patch(
            "src.services.proposal_export_service.load_verified_checkpoint_2_context",
            return_value=ctx,
        ),
        patch(
            "src.services.proposal_export_service._get_active_proposal_template",
            side_effect=ExportValidationError("No active Proposal Template found."),
        ),
    ):
        with pytest.raises(ExportValidationError, match="No active Proposal Template"):
            export_approved_proposal(
                s, run_id=run_id, storage=MagicMock(), actor="alice@noorisys.com"
            )

    # Stale approval (bound to v1 when draft is v2) blocks export
    draft_v2 = _sample_draft(run_id, doc_id, version=2)
    run.proposal_draft = draft_v2.model_dump(mode="json")
    with (
        patch(
            "src.services.proposal_approval_service.get_active_proposal_approval",
            return_value=valid_approval,
        ),
        patch(
            "src.services.proposal_approval_service.load_compliance_review",
            return_value=review_v1,
        ),
    ):
        with pytest.raises(ApprovalRequiredError, match="bound to proposal v1"):
            verify_checkpoint_2_approval(s, run_id=run_id, actor="alice@noorisys.com")


def test_placeholder_template_populated_without_duplication_or_raw_markdown() -> None:
    """Verify {{PLACEHOLDER}} template is populated in-place with no duplicate/raw MD schedule."""
    run_id = uuid4()
    doc_id = uuid4()
    est = _sample_estimate(run_id)
    draft = _sample_draft(
        run_id,
        doc_id,
        commercials_override=(
            "The total estimated cost is USD 11,000.00.\n\n"
            "### Authoritative Financial Schedule (from Deterministic Estimator)\n\n"
            "| Module | Hours | Subtotal |\n|---|---:|---:|\n"
            "| Core Platform | 100.00 h | 10,000.00 USD |\n\n"
            "- **Total Hours**: 100.00 h\n"
            "- **Base Amount**: 10,000.00 USD\n"
            "- **Final Total**: 11,000.00 USD"
        ),
    )
    tmpl = ProposalTemplate(
        id=uuid4(),
        name="Noorisys Standard RFP Proposal Template",
        version=1,
        is_active=True,
        sections=[get_section_title(k, "en") for k in PROPOSAL_SECTION_KEYS],
    )
    approval = MagicMock(
        approval_id=uuid4(),
        actor="alice@noorisys.com",
        proposal_version=1,
        review_version=1,
    )

    # Build a realistic placeholder DOCX template
    tpl_doc = Document()
    tpl_doc.add_paragraph("{{PROJECT_NAME}}")
    tpl_doc.add_paragraph("Version: {{PROPOSAL_VERSION}} | Status: {{DOCUMENT_STATUS}}")
    tpl_doc.add_paragraph("{{EXECUTIVE_SUMMARY}}")
    tpl_doc.add_paragraph("{{BUSINESS_CONTEXT}}")
    tpl_doc.add_paragraph("{{SOLUTION_OVERVIEW}}")
    tpl_doc.add_paragraph("{{ESTIMATION_SUMMARY}}")
    t_comp = tpl_doc.add_table(rows=2, cols=6)
    for i, tok in enumerate(
        [
            "{{REQ_ID}}",
            "{{TENDER_REQUIREMENT}}",
            "{{PRIORITY}}",
            "{{COMPLIANCE_STATUS}}",
            "{{PROPOSAL_RESPONSE}}",
            "{{REFERENCE}}",
        ]
    ):
        t_comp.rows[1].cells[i].text = tok
    t_mod = tpl_doc.add_table(rows=2, cols=3)
    for i, tok in enumerate(
        ["{{MODULE_NAME}}", "{{MODULE_DESCRIPTION}}", "{{MODULE_ESTIMATED_HOURS}}"]
    ):
        t_mod.rows[1].cells[i].text = tok
    t_sum = tpl_doc.add_table(rows=3, cols=2)
    t_sum.rows[0].cells[1].text = "{{DEVELOPMENT_COST}}"
    t_sum.rows[1].cells[1].text = "{{CONTINGENCY_AMOUNT}}"
    t_sum.rows[2].cells[1].text = "{{TOTAL_ESTIMATED_COST}}"
    buf = BytesIO()
    tpl_doc.save(buf)

    out_bytes = render_proposal_docx(
        draft=draft,
        tender_title="Government services portal",
        estimate=est,
        template=tmpl,
        approval=approval,
        template_bytes=buf.getvalue(),
    )
    out_doc = Document(BytesIO(out_bytes))
    body_text = "\n".join(p.text for p in out_doc.paragraphs)
    table_text = "\n".join(c.text for tbl in out_doc.tables for r in tbl.rows for c in r.cells)
    all_text = f"{body_text}\n{table_text}"

    assert "{{" not in all_text
    assert "}}" not in all_text
    assert "### Authoritative Financial Schedule" not in all_text
    assert "**Total Hours**" not in all_text
    assert "Government services portal" in body_text
    assert "RFP Proposal Draft — Approved for Submission" not in body_text
    assert "REQ-001" in table_text
    assert "Core Platform" in table_text
    assert "11,000.00 USD" in table_text


def test_integer_financial_figures_and_bad_template_zip_are_rejected() -> None:
    """Verify integer prices are caught by financial audit and bad DOCX zips are rejected."""
    run_id = uuid4()
    doc_id = uuid4()
    est = _sample_estimate(run_id)
    int_draft = _sample_draft(
        run_id,
        doc_id,
        commercials_override=(
            "USD 10,000.00 base, 1,000.00 contingency, 11,000.00 total, "
            "plus an extra $50,000 bonus fee."
        ),
    )
    fin = audit_financial_consistency(int_draft, est)
    statuses = {f.field: f.status for f in fin}
    assert statuses["unrecognized_financial_figures"] == "mismatch"

    tmpl = ProposalTemplate(
        id=uuid4(),
        name="Noorisys Standard RFP Proposal Template",
        version=1,
        is_active=True,
        sections=[get_section_title(k, "en") for k in PROPOSAL_SECTION_KEYS],
    )
    approval = MagicMock(
        approval_id=uuid4(),
        actor="alice@noorisys.com",
        proposal_version=1,
        review_version=1,
    )
    with pytest.raises(ExportValidationError, match="not a valid DOCX archive"):
        render_proposal_docx(
            draft=int_draft,
            tender_title="Test",
            estimate=est,
            template=tmpl,
            approval=approval,
            template_bytes=b"not-a-zip",
        )


def test_template_export_preserves_footer_page_fields_and_cleans_placeholders() -> None:
    """Footer PAGE/NUMPAGES XML fields survive replacement and template artifacts are removed."""
    from io import BytesIO

    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run_id = uuid4()
    doc_id = uuid4()
    draft = _sample_draft(run_id, doc_id)
    est = _sample_estimate(run_id)
    tmpl = ProposalTemplate(
        id=uuid4(),
        name="Noorisys Standard",
        version=1,
        is_active=True,
        sections=[get_section_title(k, "en") for k in PROPOSAL_SECTION_KEYS],
    )
    approval = MagicMock(
        approval_id=uuid4(),
        actor="alice@noorisys.com",
        proposal_version=1,
        review_version=1,
    )

    tpl_doc = Document()
    ftr_p = tpl_doc.sections[0].footer.paragraphs[0]
    ftr_p.add_run("Confidential — Prepared for {{CLIENT_NAME}} | Page ")
    for field_name, suffix in (("PAGE", " of "), ("NUMPAGES", "")):
        r_begin = ftr_p.add_run()
        fc1 = OxmlElement("w:fldChar")
        fc1.set(qn("w:fldCharType"), "begin")
        r_begin._r.append(fc1)
        r_instr = ftr_p.add_run()
        instr = OxmlElement("w:instrText")
        instr.text = f" {field_name} "
        r_instr._r.append(instr)
        r_end = ftr_p.add_run()
        fc2 = OxmlElement("w:fldChar")
        fc2.set(qn("w:fldCharType"), "end")
        r_end._r.append(fc2)
        if suffix:
            ftr_p.add_run(suffix)

    tpl_doc.add_heading("1. Executive Summary", level=1)
    tpl_doc.add_paragraph("Required Coverage: Tender overview")
    tpl_doc.add_paragraph("{{EXECUTIVE_SUMMARY}}")
    tpl_doc.add_heading("2.1 Empty Subheading", level=2)
    tpl_doc.add_paragraph("{{CLIENT_OBJECTIVES}}")
    tpl_doc.add_paragraph("Phases Overview: {{PROJECT_PHASES}}")
    tpl_doc.add_heading("4. Architecture", level=1)
    t_diag = tpl_doc.add_table(rows=1, cols=1)
    t_diag.rows[0].cells[0].text = "[Optional Architecture Diagram Placeholder]"
    t_purpose = tpl_doc.add_table(rows=1, cols=1)
    t_purpose.rows[0].cells[0].text = "Section Purpose: Describe architecture."
    tpl_doc.add_paragraph("{{ARCHITECTURE_OVERVIEW}}")

    buf = BytesIO()
    tpl_doc.save(buf)

    out_bytes = render_proposal_docx(
        draft=draft,
        tender_title="Government services portal",
        estimate=est,
        template=tmpl,
        approval=approval,
        template_bytes=buf.getvalue(),
    )
    out_doc = Document(BytesIO(out_bytes))
    ftr_xml = out_doc.sections[0].footer.paragraphs[0]._p.xml
    assert "PAGE" in ftr_xml
    assert "NUMPAGES" in ftr_xml
    assert "Government services portal" in out_doc.sections[0].footer.paragraphs[0].text

    body_text = "\n".join(p.text for p in out_doc.paragraphs)
    assert "Required Coverage:" not in body_text
    assert "2.1 Empty Subheading" not in body_text
    assert "Phases Overview:" not in body_text
    assert len(out_doc.tables) == 0
