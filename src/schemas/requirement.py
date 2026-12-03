"""Pydantic schemas and enums for extracted tender requirements."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class RequirementPriority(StrEnum):
    """Normalized requirement obligation level."""

    MUST = "must"
    SHOULD = "should"
    INFORMATIONAL = "informational"


class RequirementStatus(StrEnum):
    """Compliance assessment status for a requirement."""

    PENDING = "pending"
    MET = "met"
    PARTLY_MET = "partly_met"
    NOT_MET = "not_met"
    NEEDS_CLARIFICATION = "needs_clarification"


class RequirementType(StrEnum):
    """Domain classification of an extracted requirement."""

    FUNCTIONAL = "functional"
    NON_FUNCTIONAL = "non_functional"
    SECURITY = "security"
    INTEGRATION = "integration"
    LEGAL = "legal"
    SUBMISSION = "submission"
    DEADLINE = "deadline"
    EVALUATION = "evaluation"
    OTHER = "other"


class Requirement(BaseModel):
    """Structured tender requirement with traceable 1-based PDF source-page references."""

    requirement_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1)
    source_page: int = Field(ge=1)
    priority: RequirementPriority
    category: str = Field(min_length=1, max_length=128)
    status: RequirementStatus = RequirementStatus.PENDING
    notes: str = ""

    source_pages: list[int] = Field(default_factory=list)
    source_section: str | None = Field(default=None, max_length=255)
    source_excerpt: str | None = None
    language: Literal["en", "fr"] = "en"
    requirement_type: RequirementType = RequirementType.OTHER
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    is_explicit: bool = True
    clarification_required: bool = False
    related_requirement_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_source_pages(self) -> Requirement:
        """Ensure source_pages is sorted, unique, >= 1, and includes primary source_page."""
        for page in self.source_pages:
            if page < 1:
                raise ValueError("All source_pages must be >= 1.")
        merged = sorted({self.source_page, *self.source_pages})
        self.source_pages = merged
        return self
