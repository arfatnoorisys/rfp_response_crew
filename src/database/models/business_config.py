"""Business configuration ORM models: RateCard, EstimationTemplate, ProposalTemplate."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, Date, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class RateCard(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Versioned role-to-USD hourly rate card configuration."""

    __tablename__ = "rate_cards"
    __table_args__ = (
        CheckConstraint("version >= 1", name="positive_version"),
        CheckConstraint("status IN ('draft', 'approved', 'archived')", name="valid_status"),
    )

    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    effective_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    entries: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    storage_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class EstimationTemplate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Versioned Modules x Roles x Hours + Contingency estimation template."""

    __tablename__ = "estimation_templates"
    __table_args__ = (
        CheckConstraint("version >= 1", name="positive_version"),
        CheckConstraint(
            "contingency_pct >= 0 AND contingency_pct <= 100",
            name="valid_contingency_pct",
        ),
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    contingency_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal("10.00")
    )
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    storage_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)


class ProposalTemplate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Versioned fixed-section proposal template."""

    __tablename__ = "proposal_templates"
    __table_args__ = (CheckConstraint("version >= 1", name="positive_version"),)

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sections: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    original_filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    storage_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    preview_text: Mapped[str | None] = mapped_column(Text, nullable=True)
