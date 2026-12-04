"""Pydantic schemas for Phase 11 Checkpoint 2 human approval and DOCX export."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ProposalApprovalRecord(BaseModel):
    """Version-bound Checkpoint 2 human approval or rejection record."""

    approval_id: UUID
    run_id: UUID
    proposal_version: int = Field(ge=1)
    review_version: int = Field(ge=1)
    requirements_version: int = Field(ge=1)
    research_requirements_version: int | None = None
    estimate_requirements_version: int | None = None
    decision: Literal["approved", "rejected"]
    actor: str = Field(min_length=1, max_length=255)
    comments: str | None = None
    decided_at: datetime
    is_active: bool = True


class ProposalExportRecord(BaseModel):
    """Persisted metadata for a controlled DOCX export."""

    export_id: UUID
    run_id: UUID
    approval_id: UUID
    proposal_version: int = Field(ge=1)
    review_version: int = Field(ge=1)
    template_version: int = Field(ge=1)
    template_name: str = Field(min_length=1, max_length=255)
    language: Literal["en", "fr"]
    filename: str = Field(min_length=1, max_length=512)
    storage_key: str = Field(min_length=1, max_length=1024)
    checksum_sha256: str = Field(min_length=64, max_length=64)
    file_size_bytes: int = Field(ge=0)
    idempotency_key: str = Field(min_length=1, max_length=128)
    export_status: Literal["pending", "completed", "failed"]
    error_message: str | None = None
    exported_by: str | None = None
    exported_at: datetime | None = None
