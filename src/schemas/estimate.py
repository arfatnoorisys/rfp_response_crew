"""Pydantic schemas for Phase 7 Estimator effort breakdown and deterministic pricing."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class RoleEffortItem(BaseModel):
    """Effort and deterministically calculated cost for one role within a module."""

    role: str = Field(min_length=1, max_length=128)
    estimated_hours: Decimal = Field(ge=Decimal("0"))
    hourly_rate_usd: Decimal = Field(ge=Decimal("0"))
    cost_usd: Decimal = Field(ge=Decimal("0"))
    rationale: str = ""


class ModuleEstimate(BaseModel):
    """Scope, role efforts, and subtotal for one implementation module."""

    module_name: str = Field(min_length=1, max_length=255)
    scope_description: str = Field(min_length=1)
    related_requirement_ids: list[str] = Field(default_factory=list)
    role_efforts: list[RoleEffortItem] = Field(default_factory=list)
    module_hours: Decimal = Field(ge=Decimal("0"))
    module_subtotal_usd: Decimal = Field(ge=Decimal("0"))


class RoleSummary(BaseModel):
    """Aggregated hours and deterministic cost for a single role across all modules."""

    role: str = Field(min_length=1, max_length=128)
    total_hours: Decimal = Field(ge=Decimal("0"))
    hourly_rate_usd: Decimal = Field(ge=Decimal("0"))
    total_cost_usd: Decimal = Field(ge=Decimal("0"))


class EstimateResult(BaseModel):
    """Complete, validated, deterministically priced Estimator output for an RFP run."""

    run_id: UUID
    requirements_version: int = Field(ge=1)
    tender_language: Literal["en", "fr"]
    rate_card_id: UUID
    rate_card_version: int = Field(ge=1)
    estimation_template_id: UUID
    estimation_template_version: int = Field(ge=1)
    currency: str = Field(default="USD", min_length=3, max_length=8)
    modules: list[ModuleEstimate] = Field(default_factory=list)
    role_summary: list[RoleSummary] = Field(default_factory=list)
    total_hours: Decimal = Field(ge=Decimal("0"))
    base_cost_usd: Decimal = Field(ge=Decimal("0"))
    contingency_pct: Decimal = Field(ge=Decimal("0"), le=Decimal("100"))
    contingency_usd: Decimal = Field(ge=Decimal("0"))
    total_cost_usd: Decimal = Field(ge=Decimal("0"))
    assumptions: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    confidence_notes: str = ""
    calculation_duration_ms: int = Field(default=0, ge=0)
