"""Unit tests for ProviderRouter, initial assignments, retries, fallback, and cost tracking."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import BaseModel

from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.providers import (
    DEFAULT_AGENT_ROUTES,
    AgentRoute,
    BudgetExceededError,
    LLMRequest,
    LLMResponse,
    ProviderAuthError,
    ProviderName,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderRouter,
    TokenUsage,
    calculate_cost_usd,
    check_run_budget,
    record_step_cost,
)


class _EffortEstimate(BaseModel):
    days: int


class _StubProvider:
    def __init__(self, name: ProviderName, outcomes: list[LLMResponse | Exception]) -> None:
        self.provider_name = name
        self._outcomes = list(outcomes)
        self.calls: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_initial_agent_assignments() -> None:
    """Supervisor has no LLM; all five AI agents default to Gemini."""
    assert DEFAULT_AGENT_ROUTES["supervisor"].provider is None
    for agent in (
        "requirements_analyst",
        "researcher",
        "estimator",
        "writer",
        "compliance_reviewer",
    ):
        assert DEFAULT_AGENT_ROUTES[agent].provider == "gemini"


def test_supervisor_invocation_is_rejected() -> None:
    """Invoking supervisor through ProviderRouter fails fast because it uses Python logic."""
    router = ProviderRouter(providers={})
    with pytest.raises(ValueError, match="deterministic Python logic"):
        router.invoke("supervisor", LLMRequest(user_prompt="route"))


def test_central_route_override_changes_provider_without_agent_changes() -> None:
    """Overriding routes redirects an agent to Cloudflare centrally."""
    cf_resp = LLMResponse(provider="cloudflare", model="m-cf", content="ok")
    cf = _StubProvider("cloudflare", [cf_resp])
    gem = _StubProvider("gemini", [])
    router = ProviderRouter(
        providers={"gemini": gem, "cloudflare": cf},
        routes={"researcher": AgentRoute(provider="cloudflare", model="m-cf")},
    )

    resp = router.invoke("researcher", LLMRequest(user_prompt="test"))

    assert resp.provider == "cloudflare"
    assert len(cf.calls) == 1
    assert len(gem.calls) == 0


def test_retry_on_transient_error_then_succeeds() -> None:
    """Router retries transient errors up to max_retries and succeeds."""
    gem_resp = LLMResponse(provider="gemini", model="gemini-2.5-flash", content="recovered")
    gem = _StubProvider(
        "gemini",
        [
            ProviderRateLimitError("429", provider="gemini"),
            gem_resp,
        ],
    )
    router = ProviderRouter(
        providers={"gemini": gem},
        max_retries=2,
        retry_backoff_seconds=0.1,
        sleep_fn=lambda _: None,
    )

    resp = router.invoke("writer", LLMRequest(user_prompt="draft"))
    assert resp.content == "recovered"
    assert len(gem.calls) == 2


def test_permanent_error_is_not_retried_and_never_falls_back() -> None:
    """Auth or response errors fail immediately even when fallback is enabled."""
    gem = _StubProvider("gemini", [ProviderAuthError("bad key", provider="gemini")])
    cf = _StubProvider("cloudflare", [LLMResponse(provider="cloudflare", model="m", content="ok")])
    router = ProviderRouter(
        providers={"gemini": gem, "cloudflare": cf},
        routes={
            "writer": AgentRoute(
                provider="gemini",
                model="gemini-2.5-flash",
                fallback_provider="cloudflare",
                fallback_model="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
            )
        },
        max_retries=2,
        enable_fallback=True,
        sleep_fn=lambda _: None,
    )

    with pytest.raises(ProviderAuthError):
        router.invoke("writer", LLMRequest(user_prompt="draft"))

    assert len(gem.calls) == 1
    assert len(cf.calls) == 0


def test_fallback_disabled_by_default() -> None:
    """Explicit fallback route is ignored unless enable_fallback=True."""
    gem = _StubProvider("gemini", [ProviderRateLimitError("429", provider="gemini")])
    cf = _StubProvider("cloudflare", [LLMResponse(provider="cloudflare", model="m", content="ok")])
    router = ProviderRouter(
        providers={"gemini": gem, "cloudflare": cf},
        routes={
            "estimator": AgentRoute(
                provider="gemini",
                model="gemini-2.5-flash",
                fallback_provider="cloudflare",
                fallback_model="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
            )
        },
        max_retries=0,
        enable_fallback=False,
        sleep_fn=lambda _: None,
    )

    with pytest.raises(ProviderRateLimitError):
        router.invoke("estimator", LLMRequest(user_prompt="estimate"))
    assert len(cf.calls) == 0


def test_fallback_preserves_schema_and_records_actual_provider() -> None:
    """When enabled, fallback preserves response_schema and returns fallback provider/model."""
    gem = _StubProvider("gemini", [ProviderRateLimitError("429", provider="gemini")])
    cf_resp = LLMResponse(
        provider="cloudflare",
        model="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        content='{"days": 5}',
        structured_output=_EffortEstimate(days=5),
    )
    cf = _StubProvider("cloudflare", [cf_resp])
    router = ProviderRouter(
        providers={"gemini": gem, "cloudflare": cf},
        routes={
            "estimator": AgentRoute(
                provider="gemini",
                model="gemini-2.5-flash",
                fallback_provider="cloudflare",
                fallback_model="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
            )
        },
        max_retries=0,
        enable_fallback=True,
        sleep_fn=lambda _: None,
    )

    resp = router.invoke(
        "estimator",
        LLMRequest(user_prompt="estimate", response_schema=_EffortEstimate),
    )

    assert resp.provider == "cloudflare"
    assert resp.model == "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
    assert cf.calls[0].response_schema is _EffortEstimate


def test_cost_calculation_decimal_and_edge_cases() -> None:
    """Cost calculation uses Decimal and returns zero for missing usage or unknown pricing."""
    cost = calculate_cost_usd(
        "gemini",
        "gemini-2.5-flash",
        TokenUsage(input_tokens=1_000_000, output_tokens=500_000),
    )
    assert cost == Decimal("1.550000")

    assert calculate_cost_usd("gemini", "gemini-2.5-flash", TokenUsage()) == Decimal("0.000000")
    assert calculate_cost_usd(
        "gemini",
        "unknown-model",
        TokenUsage(input_tokens=100, output_tokens=50),
    ) == Decimal("0.000000")


def test_budget_check_and_duplicate_cost_prevention() -> None:
    """Budget check enforces USD 3 cap and record_step_cost skips already-completed steps."""
    run_id = uuid4()
    session = MagicMock()

    # Budget exceeded when spent == 3.00
    session.execute.return_value.scalar_one.return_value = Decimal("3.000000")
    with pytest.raises(BudgetExceededError):
        check_run_budget(session, run_id)

    # Duplicate completed step returns existing without adding a new RunStep
    existing = RunStep(
        run_id=run_id,
        agent_name="writer",
        step_name="draft",
        status="completed",
        cost_usd=Decimal("0.250000"),
        idempotency_key="step-1",
    )
    session.execute.return_value.scalar_one_or_none.return_value = existing

    returned = record_step_cost(
        session,
        run_id=run_id,
        agent_name="writer",
        step_name="draft",
        idempotency_key="step-1",
        status="completed",
        provider="gemini",
        model="gemini-2.5-flash",
        cost_usd=Decimal("0.250000"),
    )

    assert returned is existing
    session.add.assert_not_called()


def test_router_respects_budget_before_calling_provider() -> None:
    """Router raises BudgetExceededError before making any paid provider call."""
    run_id = uuid4()
    session = MagicMock()
    # get_completed_step -> None, FOR UPDATE lock, existing -> None, get_run_total_cost -> 3.00
    no_completed = MagicMock()
    no_completed.scalar_one_or_none.return_value = None
    lock_res = MagicMock()
    no_existing = MagicMock()
    no_existing.scalar_one_or_none.return_value = None
    total_cost = MagicMock()
    total_cost.scalar_one.return_value = Decimal("3.000000")
    session.execute.side_effect = [no_completed, lock_res, no_existing, total_cost]

    gem = _StubProvider("gemini", [LLMResponse(provider="gemini", model="m", content="hi")])
    router = ProviderRouter(providers={"gemini": gem})

    with pytest.raises(BudgetExceededError):
        router.invoke(
            "writer",
            LLMRequest(user_prompt="draft"),
            run_id=run_id,
            idempotency_key="writer-budget-test",
            session=session,
        )
    assert len(gem.calls) == 0


def test_router_requires_idempotency_key_for_tracked_calls() -> None:
    """Tracked invoke calls with session+run_id must supply a deterministic idempotency_key."""
    run_id = uuid4()
    session = MagicMock()
    gem = _StubProvider("gemini", [LLMResponse(provider="gemini", model="m", content="ok")])
    router = ProviderRouter(providers={"gemini": gem})
    with pytest.raises(ValueError, match="idempotency_key"):
        router.invoke("writer", LLMRequest(user_prompt="draft"), run_id=run_id, session=session)
    assert len(gem.calls) == 0


def test_reserve_budget_step_prevents_overshoot_and_tracks_embedding_cost() -> None:
    """Reservation blocks calls that would exceed $3.00 and counts embedding spend."""
    from src.providers.cost_tracker import calculate_embedding_cost_usd, reserve_budget_step

    run_id = uuid4()
    session = MagicMock()
    lock_res = MagicMock()
    no_existing = MagicMock()
    no_existing.scalar_one_or_none.return_value = None
    near_cap = MagicMock()
    near_cap.scalar_one.return_value = Decimal("2.995000")
    session.execute.side_effect = [lock_res, no_existing, near_cap]

    with pytest.raises(BudgetExceededError, match="would exceed"):
        reserve_budget_step(
            session,
            run_id=run_id,
            agent_name="writer",
            step_name="draft",
            idempotency_key="writer:v1",
            estimated_cost_usd=Decimal("0.010000"),
        )

    embed_cost = calculate_embedding_cost_usd(["Search query for case studies" * 10])
    assert embed_cost > Decimal("0")


def test_record_step_cost_inserts_new_step_and_updates_run_total() -> None:
    """Recording a new completed step persists RunStep and syncs Run.total_cost_usd."""
    run_id = uuid4()
    run = Run(
        id=run_id,
        tender_filename="rfp.pdf",
        tender_storage_key="tenders/rfp.pdf",
        total_cost_usd=Decimal("0"),
    )
    session = MagicMock()
    no_existing = MagicMock()
    no_existing.scalar_one_or_none.return_value = None
    sum_result = MagicMock()
    sum_result.scalar_one.return_value = Decimal("0.125000")
    session.execute.side_effect = [no_existing, sum_result]
    session.get.return_value = run

    step = record_step_cost(
        session,
        run_id=run_id,
        agent_name="researcher",
        step_name="evidence",
        idempotency_key="evidence-1",
        status="completed",
        provider="gemini",
        model="gemini-2.5-flash",
        usage=TokenUsage(input_tokens=1000, output_tokens=500, total_tokens=1500),
        cost_usd=Decimal("0.125000"),
        duration_ms=250,
    )

    session.add.assert_called_once_with(step)
    assert step.model_provider == "gemini"
    assert step.input_tokens == 1000
    assert run.total_cost_usd == Decimal("0.125000")


def test_response_error_is_not_retried() -> None:
    """Malformed provider output raises immediately without retries."""
    gem = _StubProvider("gemini", [ProviderResponseError("bad schema", provider="gemini")])
    router = ProviderRouter(providers={"gemini": gem}, max_retries=2, sleep_fn=lambda _: None)

    with pytest.raises(ProviderResponseError):
        router.invoke("requirements_analyst", LLMRequest(user_prompt="extract"))
    assert len(gem.calls) == 1
