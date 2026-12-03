"""Typed Pydantic schemas for Phase 4 document management, retrieval, and business config."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

DocumentCategory = Literal[
    "tender",
    "proposal",
    "case_study",
    "answer_key",
    "tech_lead_estimate",
    "supporting_document",
]

DataClassification = Literal[
    "production",
    "synthetic_test_data",
    "tender_test_data",
    "benchmark_confidential",
]

ApprovalStatus = Literal["pending_review", "approved", "rejected", "archived"]

IngestionStatus = Literal[
    "pending",
    "uploaded",
    "validating",
    "extracting",
    "needs_review",
    "chunking",
    "embedding",
    "processing",
    "indexed",
    "failed",
    "archived",
]

LanguageCode = Literal["en", "fr"]

SupportedFormat = Literal["pdf", "md", "docx", "csv", "xlsx"]

BENCHMARK_CATEGORIES: frozenset[str] = frozenset({"answer_key", "tech_lead_estimate"})
RETRIEVAL_ELIGIBLE_CATEGORIES: frozenset[str] = frozenset(
    {"proposal", "case_study", "supporting_document"}
)
RETRIEVAL_ELIGIBLE_CLASSIFICATIONS: frozenset[str] = frozenset(
    {"production", "synthetic_test_data"}
)

ALLOWED_FORMATS_BY_CATEGORY: dict[str, frozenset[SupportedFormat]] = {
    "tender": frozenset({"pdf"}),
    "proposal": frozenset({"pdf", "md", "docx"}),
    "case_study": frozenset({"pdf", "md", "docx"}),
    "answer_key": frozenset({"pdf", "md", "docx", "csv", "xlsx"}),
    "tech_lead_estimate": frozenset({"csv", "xlsx", "md", "pdf", "docx"}),
    "supporting_document": frozenset({"pdf", "md", "docx", "csv"}),
}

DEFAULT_PROPOSAL_SECTIONS: list[str] = [
    "Executive summary",
    "Understanding of needs",
    "Solution",
    "Architecture",
    "Team",
    "Plan",
    "Compliance matrix",
    "Commercials",
    "Assumptions",
]

DEFAULT_RATE_CARD_ROLES: list[str] = [
    "Tech Lead",
    "Senior Developer",
    "Developer",
    "QA Engineer",
    "UI/UX Designer",
    "Project Manager",
]


class DocumentUploadInput(BaseModel):
    """Validated metadata for uploading a document into the platform."""

    title: str = Field(min_length=1, max_length=512)
    document_type: DocumentCategory
    data_classification: DataClassification
    language: LanguageCode
    source_type: str | None = Field(default=None, max_length=64)
    source_url: str | None = Field(default=None, max_length=1024)
    client_or_project_name: str | None = Field(default=None, max_length=255)
    industry: str | None = Field(default=None, max_length=128)
    description: str | None = None
    effective_date: date | None = None
    approval_status: ApprovalStatus = "pending_review"
    associated_tender_id: UUID | None = None

    @field_validator("source_url")
    @classmethod
    def validate_source_url_scheme(cls, value: str | None) -> str | None:
        """Ensure non-empty source URLs use a valid http:// or https:// scheme."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Source URL must be a valid http:// or https:// URL.")
        return cleaned

    @model_validator(mode="after")
    def validate_classification_rules(self) -> DocumentUploadInput:
        """Enforce strict isolation between benchmark, tender, synthetic, and production data."""
        if self.document_type in BENCHMARK_CATEGORIES:
            if self.data_classification != "benchmark_confidential":
                raise ValueError(
                    "Benchmark files (answer_key, tech_lead_estimate) must use "
                    "'benchmark_confidential' classification and cannot enter production knowledge."
                )
            if self.associated_tender_id is None:
                raise ValueError(
                    "Benchmark files must be associated with an existing tender document."
                )
        elif self.data_classification == "benchmark_confidential":
            raise ValueError(
                "Only 'answer_key' and 'tech_lead_estimate' may use "
                "'benchmark_confidential' classification."
            )

        if self.document_type == "tender":
            if self.data_classification == "production":
                raise ValueError(
                    "Tender documents cannot be classified as 'production' company evidence."
                )
        return self


class ExtractedPage(BaseModel):
    """Extracted text and quality status for a single physical page (1-based)."""

    document_id: str
    page_number: int = Field(ge=1)
    text: str
    char_count: int = Field(ge=0)
    status: Literal["ok", "empty", "low_text", "likely_scanned", "error"]
    warning: str | None = None


class ExtractionResult(BaseModel):
    """Complete extraction output for an uploaded document."""

    pages: list[ExtractedPage]
    full_text: str
    total_pages: int = Field(ge=0)
    empty_pages: list[int] = Field(default_factory=list)
    low_text_pages: list[int] = Field(default_factory=list)
    likely_scanned_pages: list[int] = Field(default_factory=list)
    needs_manual_review: bool = False
    warnings: list[str] = Field(default_factory=list)


class TextChunk(BaseModel):
    """A single chunk ready for embedding and pgvector persistence."""

    chunk_index: int = Field(ge=0)
    content: str = Field(min_length=1)
    content_hash: str = Field(min_length=64, max_length=64)
    page_start: int | None = Field(default=None, ge=1)
    page_end: int | None = Field(default=None, ge=1)
    section_heading: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)


class RetrievedPassage(BaseModel):
    """Semantic search result with mandatory source attribution."""

    chunk_id: UUID
    document_id: UUID
    document_title: str
    document_type: str
    data_classification: str
    language: str
    document_version: int
    source_url: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    section_heading: str | None = None
    similarity_score: float
    content: str


class RateCardEntry(BaseModel):
    """Single role entry in a rate card."""

    role: str = Field(min_length=1, max_length=128)
    hourly_rate_usd: Decimal = Field(ge=Decimal("0"))
    active: bool = True


class RateCardCreate(BaseModel):
    """Payload to create or version a rate card."""

    effective_date: date
    entries: list[RateCardEntry] = Field(min_length=1)
    notes: str | None = None
    activate: bool = False


class EstimationTemplateItem(BaseModel):
    """Single Modules x Roles x Hours row in an estimation template."""

    module: str = Field(min_length=1, max_length=255)
    role: str = Field(min_length=1, max_length=128)
    estimated_hours: Decimal = Field(ge=Decimal("0"))
    assumptions: str = ""


class EstimationTemplateCreate(BaseModel):
    """Payload to create or version an estimation template."""

    name: str = Field(min_length=1, max_length=255)
    contingency_pct: Decimal = Field(default=Decimal("10.00"), ge=Decimal("0"), le=Decimal("100"))
    items: list[EstimationTemplateItem] = Field(min_length=1)
    activate: bool = False


class ProposalTemplateCreate(BaseModel):
    """Payload to create or version a proposal template."""

    name: str = Field(min_length=1, max_length=255)
    sections: list[str] = Field(default_factory=lambda: list(DEFAULT_PROPOSAL_SECTIONS))
    activate: bool = False


class DocumentSummary(BaseModel):
    """Lightweight read model for dashboard and document tables."""

    id: UUID
    title: str
    document_type: str
    data_classification: str
    approval_status: str
    language: str
    file_format: str
    version: int
    is_latest: bool
    ingestion_status: str
    source_type: str | None = None
    source_url: str | None = None
    created_at: datetime
    processing_error: str | None = None
