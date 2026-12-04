"""Pydantic schemas for Phase 9 Writer input contract and 9-section structured proposal draft."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from src.schemas.estimate import EstimateResult
from src.schemas.evidence import ResearchResult

ProposalSectionKey = Literal[
    "executive_summary",
    "understanding_of_needs",
    "solution",
    "architecture",
    "team",
    "plan",
    "compliance_matrix",
    "commercials",
    "assumptions",
]

PROPOSAL_SECTION_KEYS: tuple[ProposalSectionKey, ...] = (
    "executive_summary",
    "understanding_of_needs",
    "solution",
    "architecture",
    "team",
    "plan",
    "compliance_matrix",
    "commercials",
    "assumptions",
)

PROPOSAL_SECTION_TITLES: dict[ProposalSectionKey, dict[Literal["en", "fr"], str]] = {
    "executive_summary": {
        "en": "Executive Summary",
        "fr": "Résumé exécutif",
    },
    "understanding_of_needs": {
        "en": "Understanding of Needs",
        "fr": "Compréhension des besoins",
    },
    "solution": {
        "en": "Solution",
        "fr": "Solution proposée",
    },
    "architecture": {
        "en": "Architecture",
        "fr": "Architecture technique",
    },
    "team": {
        "en": "Team",
        "fr": "Équipe projet",
    },
    "plan": {
        "en": "Plan",
        "fr": "Plan de réalisation",
    },
    "compliance_matrix": {
        "en": "Compliance Matrix",
        "fr": "Matrice de conformité",
    },
    "commercials": {
        "en": "Commercials",
        "fr": "Proposition commerciale",
    },
    "assumptions": {
        "en": "Assumptions",
        "fr": "Hypothèses et exclusions",
    },
}


def get_section_title(section_key: ProposalSectionKey, language: Literal["en", "fr"]) -> str:
    """Return the localized section title for a canonical section key."""
    return PROPOSAL_SECTION_TITLES[section_key][language]


def format_money(value: Decimal) -> str:
    """Format a Decimal monetary or hour amount with two decimal places."""
    return f"{value:,.2f}"


class WriterRequirementInput(BaseModel):
    """Approved requirement passed to the Writer without mutation."""

    requirement_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1)
    priority: str = Field(min_length=1)
    category: str = ""
    source_page: int | None = Field(default=None, ge=1)
    status: str = "pending"
    notes: str = ""
    clarification_required: bool = False


class WriterInput(BaseModel):
    """Controlled, validated input contract for the Phase 9 Writer agent."""

    run_id: UUID
    requirements_version: int = Field(ge=1)
    tender_title: str = Field(min_length=1)
    tender_language: Literal["en", "fr"]
    client_name: str | None = None
    submission_context: str = ""
    deadline: str | None = None
    tender_background: str = ""
    evaluation_criteria: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    suspicious_instructions: list[str] = Field(default_factory=list)
    approved_requirements: list[WriterRequirementInput] = Field(min_length=1)
    research_result: ResearchResult
    estimate_result: EstimateResult
    correction_cycle: int = Field(default=0, ge=0, le=2)
    correction_instructions: list[dict[str, str]] = Field(default_factory=list)
    previous_sections: dict[str, str] = Field(default_factory=dict)


class ClaimReference(BaseModel):
    """Explicit traceability link between a past-project claim and Researcher evidence."""

    claim_text: str = Field(min_length=1)
    evidence_id: str = Field(min_length=1, max_length=64)
    source_document_id: UUID
    source_document_title: str = Field(min_length=1, max_length=512)
    source_location: str = Field(min_length=1, max_length=255)
    supporting_excerpt: str = Field(min_length=1)


class UnsupportedClaimWarning(BaseModel):
    """Flagged or removed claim lacking verified Researcher evidence."""

    section_key: str = Field(min_length=1)
    claim_text: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class ComplianceRowSnapshot(BaseModel):
    """Proposal-ready compliance row preserving approved requirement IDs and statuses."""

    requirement_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1)
    priority: str = Field(min_length=1)
    source_page: int | None = Field(default=None, ge=1)
    status: str = Field(min_length=1)
    proposed_response: str = ""
    evidence_references: list[str] = Field(default_factory=list)
    notes: str = ""


class ProposalSection(BaseModel):
    """One validated section of the 9-section structured proposal draft."""

    section_key: ProposalSectionKey
    section_order: int = Field(ge=1, le=9)
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1)
    language: Literal["en", "fr"]
    status: Literal["draft", "reviewed", "approved", "superseded"] = "draft"
    evidence_references: list[str] = Field(default_factory=list)
    requirement_references: list[str] = Field(default_factory=list)
    claim_references: list[ClaimReference] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ensure_non_empty_content(self) -> ProposalSection:
        if not self.content.strip():
            raise ValueError(f"Section '{self.section_key}' content cannot be blank.")
        if not self.title.strip():
            raise ValueError(f"Section '{self.section_key}' title cannot be blank.")
        return self


class ProposalDraft(BaseModel):
    """Complete, validated, persisted 9-section proposal draft for an RFP run."""

    run_id: UUID
    requirements_version: int = Field(ge=1)
    language: Literal["en", "fr"]
    version: int = Field(default=1, ge=1)
    idempotency_key: str = ""
    sections: list[ProposalSection]
    compliance_rows: list[ComplianceRowSnapshot] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    unsupported_claims: list[UnsupportedClaimWarning] = Field(default_factory=list)
    suspicious_instruction_warnings: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    generation_status: Literal["completed", "failed", "validation_failed"] = "completed"
    validation_errors: list[str] = Field(default_factory=list)
    generation_duration_ms: int = Field(default=0, ge=0)
    research_requirements_version: int | None = None
    estimate_requirements_version: int | None = None
    rate_card_version: int | None = None
    estimation_template_version: int | None = None

    @model_validator(mode="after")
    def _validate_nine_ordered_sections(self) -> ProposalDraft:
        if len(self.sections) != len(PROPOSAL_SECTION_KEYS):
            raise ValueError(
                f"ProposalDraft must contain exactly {len(PROPOSAL_SECTION_KEYS)} sections, "
                f"got {len(self.sections)}."
            )
        for idx, expected_key in enumerate(PROPOSAL_SECTION_KEYS, start=1):
            sec = self.sections[idx - 1]
            if sec.section_key != expected_key:
                raise ValueError(
                    f"Section at position {idx} must be '{expected_key}', got '{sec.section_key}'."
                )
            if sec.section_order != idx:
                raise ValueError(
                    f"Section '{sec.section_key}' has section_order={sec.section_order}, "
                    f"expected {idx}."
                )
            if sec.language != self.language:
                raise ValueError(
                    f"Section '{sec.section_key}' language '{sec.language}' does not match "
                    f"proposal language '{self.language}'."
                )
        return self
