"""Top-level Pydantic schemas for tender analysis results, contradictions, and security."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from src.schemas.requirement import Requirement, RequirementPriority


class SubmissionRequirement(BaseModel):
    """Administrative or formatting obligation for tender submission."""

    requirement_id: str | None = None
    description: str = Field(min_length=1)
    required_format: str | None = None
    mandatory_documents: list[str] = Field(default_factory=list)
    submission_method: str | None = None
    required_language: str | None = None
    signature_required: bool = False
    copies_required: str | None = None
    source_page: int = Field(ge=1)
    source_section: str | None = None
    is_mandatory: bool = True


class TenderDeadline(BaseModel):
    """Tender deadline preserving exact original date/time and optional timezone."""

    label: str = Field(min_length=1)
    original_text: str = Field(min_length=1)
    normalized_iso: str | None = None
    timezone: str | None = None
    source_page: int = Field(ge=1)
    source_section: str | None = None
    is_mandatory: bool = True
    requirement_id: str | None = None


class EvaluationCriterion(BaseModel):
    """Scoring or eligibility criterion used by the contracting authority."""

    criterion: str = Field(min_length=1)
    weight_or_score: str | None = None
    minimum_threshold: str | None = None
    is_eligibility_or_disqualification: bool = False
    source_page: int = Field(ge=1)
    source_section: str | None = None
    notes: str = ""


class RequirementContradiction(BaseModel):
    """Conflicting obligations detected across tender sections or annexes."""

    requirement_id_a: str = Field(min_length=1)
    requirement_id_b: str = Field(min_length=1)
    source_page_a: int = Field(ge=1)
    source_page_b: int = Field(ge=1)
    explanation: str = Field(min_length=1)
    clarification_required: bool = True

    @model_validator(mode="after")
    def validate_distinct_requirements(self) -> RequirementContradiction:
        """A contradiction must link two distinct requirement IDs."""
        if self.requirement_id_a == self.requirement_id_b:
            raise ValueError("Contradiction must reference two distinct requirement IDs.")
        return self


class SuspiciousInstruction(BaseModel):
    """Security finding for AI-directed or prompt-injection text inside a tender."""

    source_page: int = Field(ge=1)
    excerpt: str = Field(min_length=1)
    explanation: str = Field(min_length=1)
    severity: Literal["low", "medium", "high"] = "high"


class TenderAnalysisResult(BaseModel):
    """Complete, validated Requirements Analyst output for a tender run."""

    run_id: UUID | None = None
    tender_document_id: UUID
    detected_language: Literal["en", "fr"]
    extraction_metadata: dict[str, Any] = Field(default_factory=dict)
    requirements: list[Requirement] = Field(default_factory=list)
    submission_requirements: list[SubmissionRequirement] = Field(default_factory=list)
    deadlines: list[TenderDeadline] = Field(default_factory=list)
    evaluation_criteria: list[EvaluationCriterion] = Field(default_factory=list)
    contradictions: list[RequirementContradiction] = Field(default_factory=list)
    suspicious_instructions: list[SuspiciousInstruction] = Field(default_factory=list)
    extraction_warnings: list[str] = Field(default_factory=list)
    analysis_summary: str = ""
    pages_processed: list[int] = Field(default_factory=list)
    provider: str | None = None
    model: str | None = None

    @model_validator(mode="after")
    def validate_unique_requirement_ids(self) -> TenderAnalysisResult:
        """Ensure all extracted requirement_ids are unique within a single analysis."""
        seen: set[str] = set()
        for req in self.requirements:
            if req.requirement_id in seen:
                raise ValueError(f"Duplicate requirement_id '{req.requirement_id}' in analysis.")
            seen.add(req.requirement_id)
        return self

    def count_by_priority(self) -> dict[str, int]:
        """Return counts of requirements grouped by priority."""
        counts = {p.value: 0 for p in RequirementPriority}
        for req in self.requirements:
            counts[req.priority.value] += 1
        return counts
