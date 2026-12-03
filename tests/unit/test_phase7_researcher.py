"""Unit tests for Phase 7 Researcher agent, bilingual retrieval, and evidence integrity."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from src.agents.researcher import (
    ResearcherError,
    _MappedEvidence,
    _ResearcherLLMOutput,
    build_targeted_queries,
    run_researcher,
)
from src.database.models.approval import Approval
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.providers.base import LLMResponse, TokenUsage
from src.schemas.knowledge import RetrievedPassage
from src.services.approval_service import ApprovalConflictError, ApprovalRequiredError
from src.services.retrieval import RetrievalService, format_source_location


def _make_approved_run(language: str = "en", version: int = 1):
    run_id = uuid4()
    run = Run(
        id=run_id,
        status="completed",
        current_step="checkpoint_1_approved",
        language=language,
        tender_filename="tender.pdf",
        tender_storage_key="tenders/test/tender.pdf",
        requirements_version=version,
    )
    approval = Approval(
        id=uuid4(),
        run_id=run_id,
        checkpoint_type="compliance_matrix",
        status="approved",
        approved_by="alice@noorisys.com",
        requirements_version=version,
        approved_at=datetime.now(UTC),
    )
    reqs = [
        RequirementORM(
            id=uuid4(),
            run_id=run_id,
            requirement_id="REQ-001",
            text="The system must provide bilingual English and French citizen portal access.",
            priority="must",
            category="Functional",
            requirement_type="functional",
            status="pending",
        ),
        RequirementORM(
            id=uuid4(),
            run_id=run_id,
            requirement_id="REQ-002",
            text="The solution must enforce role-based access control and audit logging.",
            priority="must",
            category="Security",
            requirement_type="security",
            status="pending",
        ),
    ]
    return run, approval, reqs


def _mock_session(
    run: Run, approval: Approval | None, reqs: list[RequirementORM], chunk_count: int = 10
):
    session = MagicMock()
    session.get.side_effect = lambda model, pk: run if model is Run and pk == run.id else None
    session.scalar.return_value = chunk_count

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
        res.all.return_value = reqs
        return res

    session.execute.side_effect = _execute
    session.scalars.side_effect = _scalars
    return session


def test_build_targeted_queries_groups_by_type() -> None:
    run, _, reqs = _make_approved_run()
    queries = build_targeted_queries(reqs)
    assert len(queries) == 2
    assert any(q.startswith("functional:") for q in queries)
    assert any(q.startswith("security:") for q in queries)


def test_format_source_location_never_invents_page_numbers() -> None:
    md_passage = RetrievedPassage(
        chunk_id=uuid4(),
        document_id=uuid4(),
        document_title="Case Study MD",
        document_type="case_study",
        data_classification="production",
        language="en",
        document_version=1,
        page_start=None,
        page_end=None,
        section_heading="Architecture Overview",
        similarity_score=0.88,
        content="Microservice-free modular monolith.",
    )
    assert format_source_location(md_passage) == "Section: Architecture Overview"

    pdf_passage = md_passage.model_copy(
        update={"page_start": 3, "page_end": 4, "section_heading": None}
    )
    assert format_source_location(pdf_passage) == "Pages 3-4"


def test_researcher_rejects_unapproved_and_mismatched_version() -> None:
    run, approval, reqs = _make_approved_run(version=2)
    session = _mock_session(run, None, reqs)
    retrieval = MagicMock(spec=RetrievalService)
    router = MagicMock()

    with pytest.raises(ApprovalRequiredError):
        run_researcher(session, run_id=run.id, retrieval_service=retrieval, router=router)

    session_ok = _mock_session(run, approval, reqs)
    with pytest.raises((ResearcherError, ApprovalConflictError), match="version mismatch"):
        run_researcher(
            session_ok,
            run_id=run.id,
            expected_requirements_version=1,
            retrieval_service=retrieval,
            router=router,
        )


def test_researcher_preserves_synthetic_label_and_rejects_hallucinated_chunks() -> None:
    run, approval, reqs = _make_approved_run(language="fr", version=1)
    session = _mock_session(run, approval, reqs)

    real_chunk_id = uuid4()
    real_doc_id = uuid4()
    case_chunk_id = uuid4()
    case_doc_id = uuid4()

    passages = [
        RetrievedPassage(
            chunk_id=real_chunk_id,
            document_id=real_doc_id,
            document_title="Synthetic E-Gov Proposal",
            document_type="proposal",
            data_classification="synthetic_test_data",
            language="en",
            document_version=1,
            page_start=2,
            page_end=2,
            section_heading="Portal Delivery",
            similarity_score=0.82,
            content="Exact English excerpt from synthetic proposal.",
        ),
        RetrievedPassage(
            chunk_id=case_chunk_id,
            document_id=case_doc_id,
            document_title="Noorisys IAM Case Study",
            document_type="case_study",
            data_classification="production",
            language="en",
            document_version=1,
            page_start=None,
            page_end=None,
            section_heading="Security Controls",
            similarity_score=0.79,
            content="Implemented RBAC and immutable audit logs.",
        ),
    ]

    retrieval = MagicMock(spec=RetrievalService)
    retrieval.search_many.return_value = (passages, 42)

    llm_out = _ResearcherLLMOutput(
        mapped_evidence=[
            _MappedEvidence(
                chunk_id=str(real_chunk_id),
                related_requirement_ids=["REQ-001"],
                proposal_section="Solution",
                verification_status="partially_relevant",
                supporting_explanation="Cross-language match for citizen portal.",
            ),
            _MappedEvidence(
                chunk_id=str(case_chunk_id),
                related_requirement_ids=["REQ-002"],
                proposal_section="Architecture",
                verification_status="directly_supported",
                supporting_explanation="Directly proves RBAC and audit logging.",
            ),
            # Hallucinated chunk ID must be stripped deterministically by Python
            _MappedEvidence(
                chunk_id=str(uuid4()),
                related_requirement_ids=["REQ-001"],
                proposal_section="Solution",
                verification_status="directly_supported",
                supporting_explanation="Invented hospital case study.",
            ),
        ],
        unsupported_areas=["Healthcare HIPAA compliance"],
        summary="Matched 2 verified items.",
    )
    router = MagicMock()
    router.invoke.return_value = LLMResponse(
        provider="gemini",
        model="gemini-2.5-flash",
        content="{}",
        structured_output=llm_out,
        usage=TokenUsage(input_tokens=120, output_tokens=60, total_tokens=180),
    )

    result = run_researcher(
        session,
        run_id=run.id,
        retrieval_service=retrieval,
        router=router,
    )

    # Cross-language search passes language=None
    _, kwargs = retrieval.search_many.call_args
    assert kwargs["language"] is None
    assert kwargs["include_production"] is True
    assert kwargs["include_synthetic"] is True

    assert len(result.evidence_items) == 2
    assert result.evidence_items[0].is_synthetic is True
    assert (
        result.evidence_items[0].exact_excerpt == "Exact English excerpt from synthetic proposal."
    )
    assert result.evidence_items[0].original_language == "en"
    assert result.evidence_items[0].source_location == "Page 2 · Portal Delivery"
    assert result.evidence_items[1].is_synthetic is False
    assert result.evidence_items[1].source_location == "Section: Security Controls"
    assert result.synthetic_evidence_count == 1
    assert result.production_evidence_count == 1
    assert result.unsupported_areas == ["Healthcare HIPAA compliance"]


def test_researcher_returns_empty_result_with_warning_when_no_evidence_found() -> None:
    run, approval, reqs = _make_approved_run()
    session = _mock_session(run, approval, reqs)

    retrieval = MagicMock(spec=RetrievalService)
    retrieval.search_many.return_value = ([], 15)
    router = MagicMock()

    result = run_researcher(
        session,
        run_id=run.id,
        retrieval_service=retrieval,
        router=router,
    )

    assert result.evidence_items == []
    assert len(result.missing_evidence_warnings) == 1
    assert "No matching evidence" in result.summary
    router.invoke.assert_not_called()


def test_retrieval_search_many_deduplicates_overlapping_chunks() -> None:
    embedder = MagicMock()
    embedder.dimensions = 768
    embedder.embed_documents.return_value = [[0.1] * 768, [0.2] * 768]

    svc = RetrievalService(embedder=embedder)
    shared_chunk_id = uuid4()
    doc_id = uuid4()

    p_low = RetrievedPassage(
        chunk_id=shared_chunk_id,
        document_id=doc_id,
        document_title="Doc A",
        document_type="case_study",
        data_classification="production",
        language="en",
        document_version=1,
        similarity_score=0.61,
        content="Shared chunk",
    )
    p_high = p_low.model_copy(update={"similarity_score": 0.85})

    with patch.object(svc, "_search_with_vector", side_effect=[[p_low], [p_high]]):
        deduped, _ = svc.search_many(MagicMock(), ["query one", "query two"], min_similarity=0.35)

    assert len(deduped) == 1
    assert deduped[0].similarity_score == 0.85
