"""Token usage cost calculation and run_steps persistence tracking."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.database.models.run import Run
from src.database.models.run_step import RunStep
from src.providers.base import BudgetExceededError, TokenUsage

DEFAULT_RUN_BUDGET_USD = Decimal("3.00")
DEFAULT_EMBEDDING_PER_MILLION_TOKENS = Decimal("0.15")
_ONE_MILLION = Decimal("1000000")
_COST_QUANTUM = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """USD pricing per 1 million input and output tokens."""

    input_per_million: Decimal
    output_per_million: Decimal


# Verified primary-source pricing (ai.google.dev & developers.cloudflare.com).
DEFAULT_MODEL_PRICING: dict[tuple[str, str], ModelPricing] = {
    ("gemini", "gemini-2.5-flash"): ModelPricing(
        input_per_million=Decimal("0.30"),
        output_per_million=Decimal("2.50"),
    ),
    ("gemini", "gemini-2.5-pro"): ModelPricing(
        input_per_million=Decimal("1.25"),
        output_per_million=Decimal("10.00"),
    ),
    ("cloudflare", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"): ModelPricing(
        input_per_million=Decimal("0.293"),
        output_per_million=Decimal("2.253"),
    ),
    ("cloudflare", "@cf/meta/llama-3.1-8b-instruct-fp8-fast"): ModelPricing(
        input_per_million=Decimal("0.045"),
        output_per_million=Decimal("0.384"),
    ),
}


def calculate_cost_usd(
    provider: str,
    model: str,
    usage: TokenUsage | None,
    *,
    pricing: Mapping[tuple[str, str], ModelPricing] | None = None,
) -> Decimal:
    """Calculate estimated USD cost using Decimal arithmetic.

    Returns Decimal('0.000000') when usage tokens are unavailable or model pricing is unknown.
    """
    if usage is None or (usage.input_tokens is None and usage.output_tokens is None):
        return Decimal("0.000000")

    table = pricing if pricing is not None else DEFAULT_MODEL_PRICING
    model_pricing = table.get((provider, model))
    if model_pricing is None:
        return Decimal("0.000000")

    input_tokens = Decimal(usage.input_tokens or 0)
    output_tokens = Decimal(usage.output_tokens or 0)
    total = (input_tokens / _ONE_MILLION) * model_pricing.input_per_million + (
        output_tokens / _ONE_MILLION
    ) * model_pricing.output_per_million
    return total.quantize(_COST_QUANTUM)


def get_run_total_cost(session: Session, run_id: UUID) -> Decimal:
    """Return total recorded USD cost across all steps for a run."""
    stmt = select(func.coalesce(func.sum(RunStep.cost_usd), Decimal("0"))).where(
        RunStep.run_id == run_id
    )
    total = session.execute(stmt).scalar_one()
    return Decimal(total).quantize(_COST_QUANTUM)


def check_run_budget(
    session: Session,
    run_id: UUID,
    *,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    lock_row: bool = True,
) -> Decimal:
    """Return remaining USD budget for a run, raising BudgetExceededError if exhausted."""
    if lock_row:
        # Lock the Run row to serialize concurrent budget checks for the same run.
        session.execute(select(Run.id).where(Run.id == run_id).with_for_update())
    spent = get_run_total_cost(session, run_id)
    if spent >= budget_usd:
        raise BudgetExceededError(
            f"Run {run_id} has reached or exceeded the USD {budget_usd} budget (spent: {spent})."
        )
    return (budget_usd - spent).quantize(_COST_QUANTUM)


def estimate_max_request_cost_usd(
    provider: str,
    model: str | None,
    *,
    input_chars: int,
    max_output_tokens: int | None = None,
    pricing: Mapping[tuple[str, str], ModelPricing] | None = None,
) -> Decimal:
    """Estimate conservative upper-bound USD cost for a pending LLM call."""
    table = pricing if pricing is not None else DEFAULT_MODEL_PRICING
    model_pricing = table.get((provider, model or "")) if model else None
    if model_pricing is None:
        # Conservative fallback when model pricing is not in table
        model_pricing = ModelPricing(
            input_per_million=Decimal("1.25"),
            output_per_million=Decimal("10.00"),
        )
    est_input_tokens = Decimal(max(1, input_chars // 3))
    est_output_tokens = Decimal(max_output_tokens if max_output_tokens is not None else 4096)
    total = (est_input_tokens / _ONE_MILLION) * model_pricing.input_per_million + (
        est_output_tokens / _ONE_MILLION
    ) * model_pricing.output_per_million
    return total.quantize(_COST_QUANTUM)


def calculate_embedding_cost_usd(
    texts: list[str],
    *,
    rate_per_million_tokens: Decimal = DEFAULT_EMBEDDING_PER_MILLION_TOKENS,
) -> Decimal:
    """Estimate USD cost for embedding a list of texts using conservative token count."""
    if not texts:
        return Decimal("0.000000")
    est_tokens = Decimal(sum(max(1, len(t) // 4) for t in texts))
    return ((est_tokens / _ONE_MILLION) * rate_per_million_tokens).quantize(_COST_QUANTUM)


def resolve_step_cost(
    provider: str,
    model: str,
    usage: TokenUsage | None,
    *,
    estimated_cost_usd: Decimal,
    pricing: Mapping[tuple[str, str], ModelPricing] | None = None,
) -> tuple[Decimal, Literal["confirmed", "estimated"]]:
    """Return confirmed token cost when usage is available, else conservative estimate."""
    if usage is not None and (usage.input_tokens is not None or usage.output_tokens is not None):
        table = pricing if pricing is not None else DEFAULT_MODEL_PRICING
        if (provider, model) in table:
            return calculate_cost_usd(provider, model, usage, pricing=table), "confirmed"
    return max(Decimal("0"), estimated_cost_usd).quantize(_COST_QUANTUM), "estimated"


def reserve_budget_step(
    session: Session,
    *,
    run_id: UUID,
    agent_name: str,
    step_name: str,
    idempotency_key: str,
    estimated_cost_usd: Decimal,
    budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    max_steps: int | None = 40,
    lock_row: bool = True,
) -> tuple[RunStep, bool]:
    """Atomically reserve budget and step slot on a RunStep under a Run row lock.

    Returns (step, already_completed). Raises BudgetExceededError if spent + reserved +
    estimated_cost_usd would exceed budget_usd, or ValueError if max_steps would be exceeded.
    """
    if lock_row:
        session.execute(select(Run.id).where(Run.id == run_id).with_for_update())

    existing = session.execute(
        select(RunStep).where(
            RunStep.run_id == run_id,
            RunStep.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()

    if existing is not None and existing.status == "completed":
        return existing, True

    if existing is None and max_steps is not None:
        step_count = int(
            session.scalar(select(func.count(RunStep.id)).where(RunStep.run_id == run_id)) or 0
        )
        if step_count >= max_steps:
            raise ValueError(f"Run {run_id} exceeded maximum allowed steps ({max_steps}).")

    reserved = max(Decimal("0"), estimated_cost_usd).quantize(_COST_QUANTUM)
    current_total = get_run_total_cost(session, run_id)
    prior_step_cost = (
        Decimal(existing.cost_usd or 0).quantize(_COST_QUANTUM)
        if existing is not None
        else Decimal("0.000000")
    )
    projected = current_total - prior_step_cost + reserved
    if projected > budget_usd:
        raise BudgetExceededError(
            f"Run {run_id} would exceed USD {budget_usd} budget "
            f"(committed/reserved: {current_total - prior_step_cost}, requested: {reserved})."
        )

    now = datetime.now(UTC)
    if existing is not None:
        existing.status = "running"
        existing.cost_usd = reserved
        existing.started_at = now
        existing.error_message = None
        step = existing
    else:
        step = RunStep(
            run_id=run_id,
            agent_name=agent_name,
            step_name=step_name,
            status="running",
            cost_usd=reserved,
            idempotency_key=idempotency_key,
            started_at=now,
        )
        session.add(step)

    session.flush()
    run = session.get(Run, run_id)
    if run is not None:
        run.total_cost_usd = get_run_total_cost(session, run_id)
    return step, False


def get_completed_step(
    session: Session,
    run_id: UUID,
    idempotency_key: str,
) -> RunStep | None:
    """Return an existing completed RunStep for (run_id, idempotency_key), if any."""
    stmt = select(RunStep).where(
        RunStep.run_id == run_id,
        RunStep.idempotency_key == idempotency_key,
        RunStep.status == "completed",
    )
    return session.execute(stmt).scalar_one_or_none()


def reserve_run_step(
    session: Session,
    *,
    run_id: UUID,
    agent_name: str,
    step_name: str,
    idempotency_key: str,
    max_steps: int = 40,
) -> tuple[RunStep, bool]:
    """Atomically reserve a RunStep under a Run row lock before a paid call.

    Returns (step, already_completed). Raises ValueError if max_steps would be exceeded.
    """
    session.execute(select(Run.id).where(Run.id == run_id).with_for_update())

    existing = session.execute(
        select(RunStep).where(
            RunStep.run_id == run_id,
            RunStep.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()

    if existing is not None:
        if existing.status == "completed":
            return existing, True
        existing.status = "running"
        existing.started_at = datetime.now(UTC)
        existing.attempt_number = (existing.attempt_number or 0) + 1
        existing.error_message = None
        session.flush()
        return existing, False

    step_count = int(
        session.scalar(select(func.count(RunStep.id)).where(RunStep.run_id == run_id)) or 0
    )
    if step_count >= max_steps:
        raise ValueError(f"Run {run_id} exceeded maximum allowed steps ({max_steps}).")

    step = RunStep(
        run_id=run_id,
        agent_name=agent_name,
        step_name=step_name,
        status="running",
        idempotency_key=idempotency_key,
        started_at=datetime.now(UTC),
    )
    session.add(step)
    session.flush()
    return step, False


def record_step_cost(
    session: Session,
    *,
    run_id: UUID,
    agent_name: str,
    step_name: str,
    idempotency_key: str,
    status: str,
    provider: str | None = None,
    model: str | None = None,
    usage: TokenUsage | None = None,
    cost_usd: Decimal = Decimal("0"),
    duration_ms: int | None = None,
    attempt_number: int = 1,
    output_data: dict[str, Any] | None = None,
    error_message: str | None = None,
) -> RunStep:
    """Persist a RunStep with token/cost metadata, deduplicated by (run_id, idempotency_key)."""
    stmt = select(RunStep).where(
        RunStep.run_id == run_id,
        RunStep.idempotency_key == idempotency_key,
    )
    existing = session.execute(stmt).scalar_one_or_none()
    if existing is not None and existing.status == "completed":
        return existing

    completed_at = datetime.now(UTC)
    started_at = (
        completed_at - timedelta(milliseconds=duration_ms)
        if duration_ms is not None and duration_ms >= 0
        else completed_at
    )
    quantized_cost = cost_usd.quantize(_COST_QUANTUM)

    if existing is not None:
        existing.status = status
        existing.model_provider = provider
        existing.model_name = model
        existing.input_tokens = usage.input_tokens if usage else None
        existing.output_tokens = usage.output_tokens if usage else None
        existing.cost_usd = quantized_cost
        existing.attempt_number = attempt_number
        existing.started_at = started_at
        existing.completed_at = completed_at
        existing.output_data = output_data
        existing.error_message = error_message
        step = existing
    else:
        step = RunStep(
            run_id=run_id,
            agent_name=agent_name,
            step_name=step_name,
            status=status,
            model_provider=provider,
            model_name=model,
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
            cost_usd=quantized_cost,
            attempt_number=attempt_number,
            idempotency_key=idempotency_key,
            started_at=started_at,
            completed_at=completed_at,
            output_data=output_data,
            error_message=error_message,
        )
        session.add(step)

    session.flush()

    run = session.get(Run, run_id)
    if run is not None:
        run.total_cost_usd = get_run_total_cost(session, run_id)

    return step
