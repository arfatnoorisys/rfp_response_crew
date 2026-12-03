"""Deterministic financial calculation, validation, and persistence for Estimator."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.database.models.business_config import EstimationTemplate, RateCard
from src.database.models.estimate import Estimate as EstimateORM
from src.database.models.run import Run
from src.schemas.estimate import (
    EstimateResult,
    ModuleEstimate,
    RoleEffortItem,
    RoleSummary,
)

_CURRENCY_QUANTUM = Decimal("0.01")
_HUNDRED = Decimal("100")


class EstimatorConfigError(RuntimeError):
    """Raised when active RateCard or EstimationTemplate configuration is missing/invalid."""


class EstimatorValidationError(ValueError):
    """Raised when effort inputs fail role, hours, or financial validation."""


@dataclass(frozen=True, slots=True)
class ProposedRoleEffort:
    """Unpriced role effort suggestion produced by the Estimator LLM."""

    role: str
    estimated_hours: Decimal
    rationale: str = ""


@dataclass(frozen=True, slots=True)
class ProposedModule:
    """Unpriced module breakdown produced by the Estimator LLM."""

    module_name: str
    scope_description: str
    related_requirement_ids: list[str]
    role_efforts: list[ProposedRoleEffort]


def _quantize_money(value: Decimal) -> Decimal:
    return value.quantize(_CURRENCY_QUANTUM, rounding=ROUND_HALF_UP)


def _to_decimal(raw: object, *, label: str) -> Decimal:
    try:
        val = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise EstimatorValidationError(f"Invalid numeric value for {label}: '{raw}'.") from exc
    if not val.is_finite():
        raise EstimatorValidationError(f"Non-finite numeric value for {label}: '{raw}'.")
    return val


def get_active_rate_card(session: Session) -> RateCard:
    """Load the active, approved RateCard or raise EstimatorConfigError."""
    stmt = (
        select(RateCard)
        .where(RateCard.is_active.is_(True), RateCard.status == "approved")
        .order_by(RateCard.version.desc())
        .limit(1)
    )
    card = session.scalars(stmt).first()
    if card is None:
        raise EstimatorConfigError("No active approved rate card is configured.")
    return card


def get_active_estimation_template(session: Session) -> EstimationTemplate:
    """Load the active EstimationTemplate or raise EstimatorConfigError."""
    stmt = (
        select(EstimationTemplate)
        .where(EstimationTemplate.is_active.is_(True))
        .order_by(EstimationTemplate.version.desc())
        .limit(1)
    )
    tmpl = session.scalars(stmt).first()
    if tmpl is None:
        raise EstimatorConfigError("No active estimation template is configured.")
    return tmpl


def extract_hourly_rates(rate_card: RateCard) -> dict[str, Decimal]:
    """Extract active role -> Decimal hourly USD rate mapping from a RateCard."""
    rates: dict[str, Decimal] = {}
    for entry in rate_card.entries or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("active", True) is False:
            continue
        role = str(entry.get("role") or "").strip()
        if not role:
            continue
        rate = _to_decimal(entry.get("hourly_rate_usd"), label=f"rate for '{role}'")
        if rate <= Decimal("0"):
            raise EstimatorConfigError(
                f"Rate card v{rate_card.version} has non-positive rate for '{role}'."
            )
        rates[role] = _quantize_money(rate)
    if not rates:
        raise EstimatorConfigError(f"Rate card v{rate_card.version} has no active role rates.")
    return rates


def calculate_deterministic_estimate(
    *,
    run_id: UUID,
    requirements_version: int,
    tender_language: Literal["en", "fr"],
    rate_card: RateCard,
    estimation_template: EstimationTemplate,
    proposed_modules: list[ProposedModule],
    assumptions: list[str] | None = None,
    exclusions: list[str] | None = None,
    risks: list[str] | None = None,
    confidence_notes: str = "",
) -> EstimateResult:
    """Validate roles/hours and compute all costs deterministically using Decimal arithmetic."""
    t0 = time.perf_counter()
    rates_by_role = extract_hourly_rates(rate_card)
    rate_lookup_lower = {k.lower(): (k, v) for k, v in rates_by_role.items()}

    contingency_pct = _to_decimal(estimation_template.contingency_pct, label="contingency_pct")
    if contingency_pct < Decimal("0") or contingency_pct > _HUNDRED:
        raise EstimatorConfigError(
            f"Invalid contingency percentage {contingency_pct} in template "
            f"v{estimation_template.version}."
        )

    if not proposed_modules:
        raise EstimatorValidationError("Estimator produced zero implementation modules.")

    modules: list[ModuleEstimate] = []
    role_hours_acc: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    role_cost_acc: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    seen_module_names: set[str] = set()
    total_hours = Decimal("0.00")
    base_cost = Decimal("0.00")

    for mod in proposed_modules:
        mod_name = mod.module_name.strip()
        if not mod_name:
            raise EstimatorValidationError("Module name cannot be empty.")
        if mod_name.lower() in seen_module_names:
            raise EstimatorValidationError(f"Duplicate module '{mod_name}' in estimate.")
        seen_module_names.add(mod_name.lower())

        seen_roles_in_mod: set[str] = set()
        role_items: list[RoleEffortItem] = []
        mod_hours = Decimal("0.00")
        mod_subtotal = Decimal("0.00")

        for effort in mod.role_efforts:
            raw_role = effort.role.strip()
            matched = rate_lookup_lower.get(raw_role.lower())
            if matched is None:
                raise EstimatorValidationError(
                    f"Role '{raw_role}' in module '{mod_name}' is not in active rate card "
                    f"v{rate_card.version}."
                )
            canonical_role, hourly_rate = matched
            if canonical_role in seen_roles_in_mod:
                raise EstimatorValidationError(
                    f"Duplicate module-role combination: '{mod_name}' / '{canonical_role}'."
                )
            seen_roles_in_mod.add(canonical_role)

            hours = _quantize_money(_to_decimal(effort.estimated_hours, label="estimated_hours"))
            if hours < Decimal("0"):
                raise EstimatorValidationError(
                    f"Negative estimated hours ({hours}) for '{mod_name}' / '{canonical_role}'."
                )

            role_cost = _quantize_money(hours * hourly_rate)
            role_items.append(
                RoleEffortItem(
                    role=canonical_role,
                    estimated_hours=hours,
                    hourly_rate_usd=hourly_rate,
                    cost_usd=role_cost,
                    rationale=effort.rationale.strip(),
                )
            )
            mod_hours += hours
            mod_subtotal += role_cost
            role_hours_acc[canonical_role] += hours
            role_cost_acc[canonical_role] += role_cost

        mod_hours = _quantize_money(mod_hours)
        mod_subtotal = _quantize_money(mod_subtotal)
        modules.append(
            ModuleEstimate(
                module_name=mod_name,
                scope_description=mod.scope_description.strip() or mod_name,
                related_requirement_ids=list(dict.fromkeys(mod.related_requirement_ids)),
                role_efforts=role_items,
                module_hours=mod_hours,
                module_subtotal_usd=mod_subtotal,
            )
        )
        total_hours += mod_hours
        base_cost += mod_subtotal

    total_hours = _quantize_money(total_hours)
    base_cost = _quantize_money(base_cost)
    contingency_usd = _quantize_money((base_cost * contingency_pct) / _HUNDRED)
    total_cost_usd = _quantize_money(base_cost + contingency_usd)

    role_summary = [
        RoleSummary(
            role=role,
            total_hours=_quantize_money(role_hours_acc[role]),
            hourly_rate_usd=rates_by_role[role],
            total_cost_usd=_quantize_money(role_cost_acc[role]),
        )
        for role in sorted(role_hours_acc.keys())
    ]

    duration_ms = int((time.perf_counter() - t0) * 1000)
    return EstimateResult(
        run_id=run_id,
        requirements_version=requirements_version,
        tender_language=tender_language,
        rate_card_id=rate_card.id,
        rate_card_version=rate_card.version,
        estimation_template_id=estimation_template.id,
        estimation_template_version=estimation_template.version,
        currency="USD",
        modules=modules,
        role_summary=role_summary,
        total_hours=total_hours,
        base_cost_usd=base_cost,
        contingency_pct=_quantize_money(contingency_pct),
        contingency_usd=contingency_usd,
        total_cost_usd=total_cost_usd,
        assumptions=[a.strip() for a in (assumptions or []) if a and a.strip()],
        exclusions=[e.strip() for e in (exclusions or []) if e and e.strip()],
        risks=[r.strip() for r in (risks or []) if r and r.strip()],
        confidence_notes=confidence_notes.strip(),
        calculation_duration_ms=duration_ms,
    )


def save_estimate_result(
    session: Session,
    *,
    run_id: UUID,
    result: EstimateResult,
) -> EstimateORM:
    """Persist validated EstimateResult to `estimates` and `runs.estimation_result`."""
    run = session.get(Run, run_id)
    if run is None:
        raise ValueError(f"Run {run_id} does not exist.")

    bound = result.model_copy(update={"run_id": run_id})
    run.estimation_result = bound.model_dump(mode="json")

    row = session.scalars(select(EstimateORM).where(EstimateORM.run_id == run_id)).first()
    if row is None:
        row = EstimateORM(
            run_id=run_id,
            rate_card_version=bound.rate_card_version,
            estimation_template_version=bound.estimation_template_version,
            total_hours=bound.total_hours,
            base_cost_usd=bound.base_cost_usd,
            contingency_pct=bound.contingency_pct,
            contingency_usd=bound.contingency_usd,
            total_cost_usd=bound.total_cost_usd,
        )
        session.add(row)

    row.requirements_version = bound.requirements_version
    row.rate_card_id = bound.rate_card_id
    row.rate_card_version = bound.rate_card_version
    row.estimation_template_id = bound.estimation_template_id
    row.estimation_template_version = bound.estimation_template_version
    row.currency = bound.currency
    row.total_hours = bound.total_hours
    row.base_cost_usd = bound.base_cost_usd
    row.contingency_pct = bound.contingency_pct
    row.contingency_usd = bound.contingency_usd
    row.total_cost_usd = bound.total_cost_usd
    row.module_breakdown = [m.model_dump(mode="json") for m in bound.modules]
    row.role_breakdown = [r.model_dump(mode="json") for r in bound.role_summary]
    row.assumptions = list(bound.assumptions)
    row.exclusions = list(bound.exclusions)
    row.risks = list(bound.risks)
    row.confidence_notes = bound.confidence_notes or None

    session.flush()
    return row


def load_estimate_result(session: Session, run_id: UUID) -> EstimateResult | None:
    """Load and validate the persisted EstimateResult JSONB for a run, if present."""
    run = session.get(Run, run_id)
    if run is None or not run.estimation_result:
        return None
    return EstimateResult.model_validate(run.estimation_result)
