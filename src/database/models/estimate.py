"""Estimate ORM model storing deterministic Estimator breakdowns and pricing."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from src.database.models.run import Run


class Estimate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persists the deterministic effort and pricing estimate for an RFP run."""

    __tablename__ = "estimates"
    __table_args__ = (
        CheckConstraint("requirements_version >= 1", name="positive_requirements_version"),
        CheckConstraint("rate_card_version >= 1", name="positive_rate_card_version"),
        CheckConstraint("estimation_template_version >= 1", name="positive_template_version"),
        CheckConstraint("total_hours >= 0", name="non_negative_total_hours"),
        CheckConstraint("base_cost_usd >= 0", name="non_negative_base_cost"),
        CheckConstraint(
            "contingency_pct >= 0 AND contingency_pct <= 100",
            name="valid_contingency_pct",
        ),
        CheckConstraint("contingency_usd >= 0", name="non_negative_contingency"),
        CheckConstraint("total_cost_usd >= 0", name="non_negative_total_cost"),
    )

    run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    requirements_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    rate_card_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("rate_cards.id", ondelete="SET NULL"),
        nullable=True,
    )
    rate_card_version: Mapped[int] = mapped_column(Integer, nullable=False)
    estimation_template_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("estimation_templates.id", ondelete="SET NULL"),
        nullable=True,
    )
    estimation_template_version: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    total_hours: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    base_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    contingency_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    contingency_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    total_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    module_breakdown: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    role_breakdown: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    assumptions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    exclusions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    risks: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    confidence_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    run: Mapped[Run] = relationship(back_populates="estimate")
