"""Unit tests for Phase 7 Estimator agent and deterministic Decimal pricing."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from src.agents.estimator import (
    _EstimatorLLMOutput,
    _LLMModuleBreakdown,
    _LLMRoleEffort,
    run_estimator,
)
from src.database.models.approval import Approval
from src.database.models.business_config import EstimationTemplate, RateCard
from src.database.models.requirement import Requirement as RequirementORM
from src.database.models.run import Run
from src.providers.base import LLMResponse, TokenUsage
from src.services.estimation_service import (
    EstimatorConfigError,
    EstimatorValidationError,
    ProposedModule,
    ProposedRoleEffort,
    calculate_deterministic_estimate,
)


def _sample_rate_card() -> RateCard:
    return RateCard(
        id=uuid4(),
        version=3,
        effective_date=date(2026, 1, 1),
        status="approved",
        is_active=True,
        entries=[
            {"role": "Tech Lead", "hourly_rate_usd": "45.00", "active": True},
            {"role": "Senior Developer", "hourly_rate_usd": "40.00", "active": True},
            {"role": "QA Engineer", "hourly_rate_usd": "25.00", "active": True},
        ],
    )


def _sample_template(contingency_pct: Decimal = Decimal("15.00")) -> EstimationTemplate:
    return EstimationTemplate(
        id=uuid4(),
        name="Standard Software Delivery",
        version=2,
        is_active=True,
        contingency_pct=contingency_pct,
        items=[
            {
                "module": "Discovery",
                "role": "Tech Lead",
                "estimated_hours": "40",
                "assumptions": "Baseline",
            }
        ],
    )


def test_deterministic_decimal_pricing_calculation() -> None:
    rc = _sample_rate_card()
    tpl = _sample_template(Decimal("12.50"))
    run_id = uuid4()

    result = calculate_deterministic_estimate(
        run_id=run_id,
        requirements_version=2,
        tender_language="en",
        rate_card=rc,
        estimation_template=tpl,
        proposed_modules=[
            ProposedModule(
                module_name="Backend API",
                scope_description="Core REST API",
                related_requirement_ids=["REQ-001"],
                role_efforts=[
                    ProposedRoleEffort(role="Tech Lead", estimated_hours=Decimal("10.5")),
                    ProposedRoleEffort(role="Senior Developer", estimated_hours=Decimal("100")),
                ],
            ),
            ProposedModule(
                module_name="Testing & QA",
                scope_description="Automated QA",
                related_requirement_ids=["REQ-002"],
                role_efforts=[
                    ProposedRoleEffort(role="QA Engineer", estimated_hours=Decimal("40")),
                ],
            ),
        ],
    )

    # 10.5 * 45 = 472.50; 100 * 40 = 4000.00; 40 * 25 = 1000.00 => Base = 5472.50
    # Contingency 12.50% of 5472.50 = 684.0625 -> 684.06
    # Total = 5472.50 + 684.06 = 6156.56
    assert result.total_hours == Decimal("150.50")
    assert result.base_cost_usd == Decimal("5472.50")
    assert result.contingency_pct == Decimal("12.50")
    assert result.contingency_usd == Decimal("684.06")
    assert result.total_cost_usd == Decimal("6156.56")
    assert result.rate_card_version == 3
    assert result.estimation_template_version == 2


def test_deterministic_pricing_rejects_unknown_role_negative_hours_and_duplicates() -> None:
    rc = _sample_rate_card()
    tpl = _sample_template()
    run_id = uuid4()

    with pytest.raises(EstimatorValidationError, match="not in active rate card"):
        calculate_deterministic_estimate(
            run_id=run_id,
            requirements_version=1,
            tender_language="en",
            rate_card=rc,
            estimation_template=tpl,
            proposed_modules=[
                ProposedModule(
                    module_name="Mod A",
                    scope_description="Desc",
                    related_requirement_ids=[],
                    role_efforts=[
                        ProposedRoleEffort(
                            role="Principal Architect", estimated_hours=Decimal("10")
                        )
                    ],
                )
            ],
        )

    with pytest.raises(EstimatorValidationError, match="Negative estimated hours"):
        calculate_deterministic_estimate(
            run_id=run_id,
            requirements_version=1,
            tender_language="en",
            rate_card=rc,
            estimation_template=tpl,
            proposed_modules=[
                ProposedModule(
                    module_name="Mod A",
                    scope_description="Desc",
                    related_requirement_ids=[],
                    role_efforts=[
                        ProposedRoleEffort(role="Tech Lead", estimated_hours=Decimal("-5"))
                    ],
                )
            ],
        )

    with pytest.raises(EstimatorValidationError, match="Duplicate module-role"):
        calculate_deterministic_estimate(
            run_id=run_id,
            requirements_version=1,
            tender_language="en",
            rate_card=rc,
            estimation_template=tpl,
            proposed_modules=[
                ProposedModule(
                    module_name="Mod A",
                    scope_description="Desc",
                    related_requirement_ids=[],
                    role_efforts=[
                        ProposedRoleEffort(role="Tech Lead", estimated_hours=Decimal("5")),
                        ProposedRoleEffort(role="Tech Lead", estimated_hours=Decimal("10")),
                    ],
                )
            ],
        )


def test_estimator_agent_stops_when_active_rate_card_missing() -> None:
    run_id = uuid4()
    run = Run(
        id=run_id,
        status="completed",
        current_step="checkpoint_1_approved",
        language="en",
        tender_filename="t.pdf",
        tender_storage_key="tenders/t.pdf",
        requirements_version=1,
    )
    approval = Approval(
        id=uuid4(),
        run_id=run_id,
        checkpoint_type="compliance_matrix",
        status="approved",
        approved_by="alice@noorisys.com",
        requirements_version=1,
        approved_at=datetime.now(UTC),
    )

    session = MagicMock()
    session.get.return_value = run

    def _execute(stmt):
        res = MagicMock()
        res.scalar_one_or_none.return_value = approval if "FROM approvals" in str(stmt) else None
        return res

    def _scalars(stmt):
        res = MagicMock()
        text = str(stmt)
        if "FROM requirements" in text:
            res.all.return_value = [
                RequirementORM(
                    id=uuid4(),
                    run_id=run_id,
                    requirement_id="REQ-001",
                    text="Scope item",
                    priority="must",
                    status="pending",
                )
            ]
        else:
            res.first.return_value = None  # No active RateCard
            res.all.return_value = []
        return res

    session.execute.side_effect = _execute
    session.scalars.side_effect = _scalars

    with pytest.raises(EstimatorConfigError, match="No active approved rate card"):
        run_estimator(session, run_id=run_id, router=MagicMock())


def test_estimator_agent_executes_and_uses_python_pricing() -> None:
    run_id = uuid4()
    rc = _sample_rate_card()
    tpl = _sample_template(Decimal("15.00"))
    run = Run(
        id=run_id,
        status="completed",
        current_step="checkpoint_1_approved",
        language="fr",
        tender_filename="t.pdf",
        tender_storage_key="tenders/t.pdf",
        requirements_version=1,
    )
    approval = Approval(
        id=uuid4(),
        run_id=run_id,
        checkpoint_type="compliance_matrix",
        status="approved",
        approved_by="alice@noorisys.com",
        requirements_version=1,
        approved_at=datetime.now(UTC),
    )
    reqs = [
        RequirementORM(
            id=uuid4(),
            run_id=run_id,
            requirement_id="REQ-001",
            text="Développement d'un portail web.",
            priority="must",
            category="Frontend",
            requirement_type="functional",
            status="pending",
        )
    ]

    session = MagicMock()
    session.get.return_value = run

    def _execute(stmt):
        res = MagicMock()
        res.scalar_one_or_none.return_value = approval if "FROM approvals" in str(stmt) else None
        return res

    def _scalars(stmt):
        res = MagicMock()
        text = str(stmt)
        if "FROM rate_cards" in text:
            res.first.return_value = rc
        elif "FROM estimation_templates" in text:
            res.first.return_value = tpl
        elif "FROM requirements" in text:
            res.all.return_value = reqs
        else:
            res.first.return_value = None
            res.all.return_value = []
        return res

    session.execute.side_effect = _execute
    session.scalars.side_effect = _scalars

    llm_out = _EstimatorLLMOutput(
        modules=[
            _LLMModuleBreakdown(
                module_name="Web Portal",
                scope_description="Bilingual portal",
                related_requirement_ids=["REQ-001"],
                role_efforts=[_LLMRoleEffort(role="Senior Developer", estimated_hours=50.0)],
            )
        ],
        assumptions=["Single phase delivery"],
    )
    router = MagicMock()
    router.invoke.return_value = LLMResponse(
        provider="gemini",
        model="gemini-2.5-flash",
        content="{}",
        structured_output=llm_out,
        usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
    )

    estimate = run_estimator(session, run_id=run_id, router=router)
    assert estimate.base_cost_usd == Decimal("2000.00")
    assert estimate.contingency_usd == Decimal("300.00")
    assert estimate.total_cost_usd == Decimal("2300.00")
    assert estimate.tender_language == "fr"
