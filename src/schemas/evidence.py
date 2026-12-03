"""Pydantic schemas for Phase 7 Researcher evidence and source traceability."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

VerificationStatus = Literal[
    "directly_supported",
    "partially_relevant",
    "contextual",
    "no_matching_evidence",
]


class EvidenceItemSchema(BaseModel):
    """A single verifiable evidence item retrieved from the approved proposal/case-study library."""

    evidence_id: str = Field(min_length=1, max_length=64)
    run_id: UUID
    requirements_version: int = Field(ge=1)
    related_requirement_ids: list[str] = Field(default_factory=list)
    source_document_id: UUID
    source_chunk_id: UUID
    source_document_title: str = Field(min_length=1, max_length=512)
    source_document_type: str = Field(min_length=1, max_length=32)
    data_classification: str = Field(default="production", max_length=32)
    original_language: Literal["en", "fr"]
    exact_excerpt: str = Field(min_length=1)
    page_start: int | None = Field(default=None, ge=1)
    page_end: int | None = Field(default=None, ge=1)
    section_heading: str | None = Field(default=None, max_length=512)
    source_location: str = Field(min_length=1, max_length=255)
    source_url: str | None = Field(default=None, max_length=1024)
    proposal_section: str | None = Field(default=None, max_length=128)
    relevance_score: float = Field(ge=0.0, le=1.0)
    retrieval_method: str = Field(default="pgvector_cosine", max_length=64)
    supporting_explanation: str = ""
    verification_status: VerificationStatus = "contextual"
    is_synthetic: bool = False


class MissingEvidenceWarning(BaseModel):
    """Explicit warning when approved requirements lack matching library evidence."""

    area: str = Field(min_length=1)
    related_requirement_ids: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1)


class ResearchResult(BaseModel):
    """Complete, validated Researcher output for an RFP run."""

    run_id: UUID
    requirements_version: int = Field(ge=1)
    tender_language: Literal["en", "fr"]
    evidence_items: list[EvidenceItemSchema] = Field(default_factory=list)
    unsupported_areas: list[str] = Field(default_factory=list)
    missing_evidence_warnings: list[MissingEvidenceWarning] = Field(default_factory=list)
    queries_executed: list[str] = Field(default_factory=list)
    retrieval_duration_ms: int = Field(default=0, ge=0)
    matched_document_count: int = Field(default=0, ge=0)
    synthetic_evidence_count: int = Field(default=0, ge=0)
    production_evidence_count: int = Field(default=0, ge=0)
    summary: str = ""

    def by_proposal_section(self) -> dict[str, list[EvidenceItemSchema]]:
        """Group evidence items by target proposal section."""
        grouped: dict[str, list[EvidenceItemSchema]] = {}
        for item in self.evidence_items:
            key = item.proposal_section or "General"
            grouped.setdefault(key, []).append(item)
        return grouped
