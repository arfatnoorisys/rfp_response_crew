"""Pydantic schemas for Phase 10 Compliance Reviewer outputs and correction requests."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

CoverageStatus = Literal[
    "covered",
    "partially_covered",
    "not_covered",
    "needs_clarification",
    "not_applicable",
]

ClaimVerificationStatus = Literal[
    "verified",
    "unsupported",
    "missing_evidence",
    "cross_run_mismatch",
]

FinancialStatus = Literal["matched", "mismatch", "missing"]

OverallReviewStatus = Literal[
    "passed",
    "passed_with_warnings",
    "failed",
    "needs_human_decision",
]


class RequirementReview(BaseModel):
    """Per-requirement compliance audit result."""

    requirement_id: str = Field(min_length=1, max_length=64)
    requirement_text: str = Field(min_length=1)
    priority: str = Field(min_length=1)
    source_page: int | None = Field(default=None, ge=1)
    approved_status: str = Field(min_length=1)
    coverage_status: CoverageStatus
    proposal_sections: list[str] = Field(default_factory=list)
    proposal_response: str = ""
    explanation: str = ""
    evidence_references: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class ClaimReview(BaseModel):
    """Per-claim past-project evidence verification result."""

    claim_id: str = Field(min_length=1, max_length=64)
    proposal_section: str = Field(min_length=1)
    claim_text: str = Field(min_length=1)
    evidence_references: list[str] = Field(default_factory=list)
    source_document_id: UUID | None = None
    source_location: str = ""
    verification_status: ClaimVerificationStatus
    explanation: str = ""


class FinancialReview(BaseModel):
    """Deterministic comparison of a proposal commercial field against Estimator output."""

    field: str = Field(min_length=1)
    proposal_value: str | None = None
    estimator_value: str | None = None
    status: FinancialStatus
    explanation: str = ""


class CorrectionRequest(BaseModel):
    """Actionable correction instruction returned to the Writer."""

    target_id: str = Field(min_length=1, max_length=128)
    affected_section: str = Field(min_length=1, max_length=64)
    issue: str = Field(min_length=1)
    why_it_matters: str = Field(min_length=1)
    required_correction: str = Field(min_length=1)
    authoritative_source: str = Field(min_length=1)
    expected_validation: str = Field(min_length=1)


class ComplianceReview(BaseModel):
    """Complete persisted Phase 10 Compliance Review result."""

    run_id: UUID
    proposal_version: int = Field(ge=1)
    review_version: int = Field(default=1, ge=1)
    requirements_version: int = Field(ge=1)
    research_requirements_version: int | None = None
    estimate_requirements_version: int | None = None
    correction_cycle: int = Field(default=0, ge=0, le=2)
    overall_status: OverallReviewStatus
    requirement_reviews: list[RequirementReview] = Field(default_factory=list)
    claim_reviews: list[ClaimReview] = Field(default_factory=list)
    financial_reviews: list[FinancialReview] = Field(default_factory=list)
    critical_gaps: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    correction_requests: list[CorrectionRequest] = Field(default_factory=list)
    contradiction_findings: list[str] = Field(default_factory=list)
    suspicious_instruction_warnings: list[str] = Field(default_factory=list)
    idempotency_key: str = ""
    review_duration_ms: int = Field(default=0, ge=0)
