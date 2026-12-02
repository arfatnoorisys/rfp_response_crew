"""Pure-Python helpers for context-aware Document Upload metadata construction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from src.schemas.knowledge import (
    ApprovalStatus,
    DataClassification,
    DocumentCategory,
    DocumentUploadInput,
    LanguageCode,
)


@dataclass(frozen=True)
class UploadWorkflowSpec:
    """Configuration for a single Document Upload workflow."""

    label: str
    document_type: DocumentCategory
    default_classification: DataClassification
    default_approval: ApprovalStatus
    source_type: str
    allowed_extensions: tuple[str, ...]
    allow_multiple: bool
    show_language: bool
    show_source_url: bool
    require_source_url: bool
    show_additional_details: bool
    require_associated_tender: bool
    help_text: str


UPLOAD_WORKFLOWS: dict[str, UploadWorkflowSpec] = {
    "Tender PDFs": UploadWorkflowSpec(
        label="Tender PDFs",
        document_type="tender",
        default_classification="tender_test_data",
        default_approval="approved",
        source_type="tender_upload",
        allowed_extensions=("pdf",),
        allow_multiple=True,
        show_language=True,
        show_source_url=False,
        require_source_url=False,
        show_additional_details=False,
        require_associated_tender=False,
        help_text=(
            "Upload English or French tender PDFs. Stored and extracted with page references; "
            "excluded from company evidence search."
        ),
    ),
    "Proposal examples": UploadWorkflowSpec(
        label="Proposal examples",
        document_type="proposal",
        default_classification="synthetic_test_data",
        default_approval="pending_review",
        source_type="synthetic_example",
        allowed_extensions=("pdf", "md", "docx"),
        allow_multiple=True,
        show_language=True,
        show_source_url=False,
        require_source_url=False,
        show_additional_details=False,
        require_associated_tender=False,
        help_text=(
            "Synthetic proposal examples used for testing. Automatically labelled as synthetic "
            "test data so they are never treated as real Noorisys client work."
        ),
    ),
    "Company case studies": UploadWorkflowSpec(
        label="Company case studies",
        document_type="case_study",
        default_classification="production",
        default_approval="pending_review",
        source_type="noorisys_website",
        allowed_extensions=("pdf", "md", "docx"),
        allow_multiple=True,
        show_language=True,
        show_source_url=True,
        require_source_url=True,
        show_additional_details=True,
        require_associated_tender=False,
        help_text=(
            "Published Noorisys case studies. A source URL is required to preserve provenance."
        ),
    ),
    "Answer keys (Benchmark)": UploadWorkflowSpec(
        label="Answer keys (Benchmark)",
        document_type="answer_key",
        default_classification="benchmark_confidential",
        default_approval="approved",
        source_type="benchmark_admin",
        allowed_extensions=("pdf", "md", "docx", "csv", "xlsx"),
        allow_multiple=False,
        show_language=False,
        show_source_url=False,
        require_source_url=False,
        show_additional_details=False,
        require_associated_tender=True,
        help_text=(
            "Confidential evaluation answer key linked to a tender. "
            "Strictly isolated from all agent and knowledge-library search."
        ),
    ),
    "Tech lead estimates (Benchmark)": UploadWorkflowSpec(
        label="Tech lead estimates (Benchmark)",
        document_type="tech_lead_estimate",
        default_classification="benchmark_confidential",
        default_approval="approved",
        source_type="benchmark_admin",
        allowed_extensions=("csv", "xlsx", "md", "pdf", "docx"),
        allow_multiple=False,
        show_language=False,
        show_source_url=False,
        require_source_url=False,
        show_additional_details=False,
        require_associated_tender=True,
        help_text=(
            "Confidential independent tech lead estimate linked to a tender. "
            "Strictly isolated from agent retrieval."
        ),
    ),
    "Other supporting documents": UploadWorkflowSpec(
        label="Other supporting documents",
        document_type="supporting_document",
        default_classification="production",
        default_approval="pending_review",
        source_type="supporting_upload",
        allowed_extensions=("pdf", "md", "docx", "csv"),
        allow_multiple=True,
        show_language=True,
        show_source_url=True,
        require_source_url=False,
        show_additional_details=False,
        require_associated_tender=False,
        help_text="Approved company capabilities, certifications, or technical architectures.",
    ),
}


def resolve_document_title(filename: str, optional_title: str | None, file_count: int) -> str:
    """Use optional title only for single-file uploads; otherwise default to filename."""
    if file_count == 1 and optional_title and optional_title.strip():
        return optional_title.strip()
    return filename


def build_upload_metadata(
    workflow_key: str,
    *,
    filename: str,
    file_count: int,
    optional_title: str | None = None,
    language: LanguageCode = "en",
    source_url: str | None = None,
    client_or_project_name: str | None = None,
    industry: str | None = None,
    description: str | None = None,
    associated_tender_id: UUID | str | None = None,
) -> DocumentUploadInput:
    """Build validated DocumentUploadInput with automatic internal defaults per workflow."""
    spec = UPLOAD_WORKFLOWS[workflow_key]
    cleaned_url = source_url.strip() if source_url else ""
    if spec.require_source_url and not cleaned_url:
        raise ValueError("Source URL is required for published Noorisys case studies.")
    if spec.require_associated_tender and associated_tender_id is None:
        raise ValueError("Please select the associated tender.")

    tender_uuid: UUID | None = None
    if associated_tender_id is not None:
        tender_uuid = (
            associated_tender_id
            if isinstance(associated_tender_id, UUID)
            else UUID(str(associated_tender_id))
        )

    title = resolve_document_title(filename, optional_title, file_count)
    return DocumentUploadInput(
        title=title,
        document_type=spec.document_type,
        data_classification=spec.default_classification,
        language=language,
        source_type=spec.source_type,
        source_url=cleaned_url or None,
        client_or_project_name=(client_or_project_name.strip() if client_or_project_name else None)
        or None,
        industry=(industry.strip() if industry else None) or None,
        description=(description.strip() if description else None) or None,
        effective_date=None,
        approval_status=spec.default_approval,
        associated_tender_id=tender_uuid,
    )


def language_filter_label(value: Literal["All", "en", "fr"] | str) -> str:
    """Display label for 'All' / 'en' / 'fr' selectors."""
    if value == "All":
        return "All"
    return "English" if value == "en" else ("French" if value == "fr" else value)
