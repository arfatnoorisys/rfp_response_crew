"""Business configuration services: RateCard, EstimationTemplate, ProposalTemplate."""

from __future__ import annotations

import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from src.config import Settings
from src.database.models.business_config import (
    EstimationTemplate,
    ProposalTemplate,
    RateCard,
)
from src.schemas.knowledge import (
    DEFAULT_PROPOSAL_SECTIONS,
    EstimationTemplateCreate,
    EstimationTemplateItem,
    ProposalTemplateCreate,
    RateCardCreate,
)
from src.services.auth_service import ADMIN_ROLES, require_role
from src.services.extraction import extract_document
from src.services.file_validation import validate_uploaded_file
from src.storage.s3 import S3Storage, business_data_key


def _next_version(
    session: Session, model_cls: type[RateCard | EstimationTemplate | ProposalTemplate]
) -> int:
    current_max = session.scalar(select(func.max(model_cls.version)))
    return int(current_max or 0) + 1


def create_rate_card(
    session: Session,
    payload: RateCardCreate,
    *,
    storage: S3Storage | None = None,
    actor: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> RateCard:
    """Create a new versioned rate card, optionally activating it for its effective period."""
    require_role(
        actor,
        allowed_roles=ADMIN_ROLES,
        settings=settings,
        oidc_claims=oidc_claims,
        resource_name="rate card management",
    )
    seen_roles: set[str] = set()
    for entry in payload.entries:
        norm = entry.role.strip().lower()
        if norm in seen_roles:
            raise ValueError(f"Duplicate role in rate card: '{entry.role}'.")
        seen_roles.add(norm)

    version = _next_version(session, RateCard)
    serialized_entries = [
        {
            "role": e.role.strip(),
            "hourly_rate_usd": str(e.hourly_rate_usd),
            "active": e.active,
        }
        for e in payload.entries
    ]

    storage_key: str | None = None
    if storage is not None:
        storage_key = business_data_key("rate-cards", version, f"rate-card-v{version}.json")
        body = json.dumps(
            {
                "version": version,
                "effective_date": payload.effective_date.isoformat(),
                "entries": serialized_entries,
            },
            indent=2,
        ).encode("utf-8")
        storage.upload_bytes(storage_key, body, content_type="application/json")

    if payload.activate:
        session.execute(
            update(RateCard)
            .where(RateCard.effective_date == payload.effective_date, RateCard.is_active.is_(True))
            .values(is_active=False)
        )

    card = RateCard(
        version=version,
        effective_date=payload.effective_date,
        status="approved" if payload.activate else "draft",
        is_active=payload.activate,
        entries=serialized_entries,
        storage_key=storage_key,
        notes=payload.notes,
    )
    session.add(card)
    session.flush()
    return card


def activate_rate_card(
    session: Session,
    rate_card_id: UUID,
    *,
    actor: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> RateCard:
    """Approve and activate a rate card, deactivating others for the same effective date."""
    require_role(
        actor,
        allowed_roles=ADMIN_ROLES,
        settings=settings,
        oidc_claims=oidc_claims,
        resource_name="rate card activation",
    )
    card = session.get(RateCard, rate_card_id)
    if card is None:
        raise LookupError(f"Rate card '{rate_card_id}' not found.")
    session.execute(
        update(RateCard)
        .where(RateCard.effective_date == card.effective_date, RateCard.id != card.id)
        .values(is_active=False)
    )
    card.status = "approved"
    card.is_active = True
    session.flush()
    return card


def list_rate_cards(session: Session) -> list[RateCard]:
    """Return all rate cards ordered by newest version first."""
    return list(session.scalars(select(RateCard).order_by(RateCard.version.desc())).all())


def create_estimation_template(
    session: Session,
    payload: EstimationTemplateCreate,
    *,
    storage: S3Storage | None = None,
    actor: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> EstimationTemplate:
    """Create a new versioned Modules x Roles x Hours + Contingency estimation template."""
    require_role(
        actor,
        allowed_roles=ADMIN_ROLES,
        settings=settings,
        oidc_claims=oidc_claims,
        resource_name="estimation template management",
    )
    version = _next_version(session, EstimationTemplate)
    serialized_items = [
        {
            "module": item.module.strip(),
            "role": item.role.strip(),
            "estimated_hours": str(item.estimated_hours),
            "assumptions": item.assumptions.strip(),
        }
        for item in payload.items
    ]

    storage_key: str | None = None
    if storage is not None:
        storage_key = business_data_key(
            "estimation-templates", version, f"estimation-template-v{version}.json"
        )
        body = json.dumps(
            {
                "name": payload.name,
                "version": version,
                "contingency_pct": str(payload.contingency_pct),
                "items": serialized_items,
            },
            indent=2,
        ).encode("utf-8")
        storage.upload_bytes(storage_key, body, content_type="application/json")

    if payload.activate:
        session.execute(
            update(EstimationTemplate)
            .where(EstimationTemplate.is_active.is_(True))
            .values(is_active=False)
        )

    tmpl = EstimationTemplate(
        name=payload.name.strip(),
        version=version,
        is_active=payload.activate,
        contingency_pct=payload.contingency_pct,
        items=serialized_items,
        storage_key=storage_key,
    )
    session.add(tmpl)
    session.flush()
    return tmpl


def activate_estimation_template(
    session: Session,
    template_id: UUID,
    *,
    actor: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> EstimationTemplate:
    """Activate an estimation template version and deactivate previous active versions."""
    require_role(
        actor,
        allowed_roles=ADMIN_ROLES,
        settings=settings,
        oidc_claims=oidc_claims,
        resource_name="estimation template activation",
    )
    tmpl = session.get(EstimationTemplate, template_id)
    if tmpl is None:
        raise LookupError(f"Estimation template '{template_id}' not found.")
    session.execute(
        update(EstimationTemplate).where(EstimationTemplate.id != tmpl.id).values(is_active=False)
    )
    tmpl.is_active = True
    session.flush()
    return tmpl


def list_estimation_templates(session: Session) -> list[EstimationTemplate]:
    """Return all estimation templates ordered by newest version first."""
    return list(
        session.scalars(
            select(EstimationTemplate).order_by(EstimationTemplate.version.desc())
        ).all()
    )


def compute_deterministic_estimate(
    items: list[EstimationTemplateItem],
    contingency_pct: Decimal,
    hourly_rates_by_role: dict[str, Decimal],
) -> dict[str, Decimal]:
    """Deterministically compute base hours, base cost, contingency, and total USD."""
    total_hours = Decimal("0")
    base_cost = Decimal("0")
    for item in items:
        hours = item.estimated_hours
        rate = hourly_rates_by_role.get(item.role.strip(), Decimal("0"))
        total_hours += hours
        base_cost += hours * rate

    contingency_cost = (base_cost * contingency_pct) / Decimal("100")
    total_cost = base_cost + contingency_cost
    return {
        "total_hours": total_hours.quantize(Decimal("0.01")),
        "base_cost_usd": base_cost.quantize(Decimal("0.01")),
        "contingency_usd": contingency_cost.quantize(Decimal("0.01")),
        "total_cost_usd": total_cost.quantize(Decimal("0.01")),
    }


def create_proposal_template(
    session: Session,
    payload: ProposalTemplateCreate,
    *,
    filename: str | None = None,
    file_bytes: bytes | None = None,
    storage: S3Storage | None = None,
    actor: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> ProposalTemplate:
    """Create a new versioned fixed-section proposal template, optionally backed by DOCX/MD."""
    require_role(
        actor,
        allowed_roles=ADMIN_ROLES,
        settings=settings,
        oidc_claims=oidc_claims,
        resource_name="proposal template management",
    )
    sections = [s.strip() for s in payload.sections if s.strip()] or list(DEFAULT_PROPOSAL_SECTIONS)
    version = _next_version(session, ProposalTemplate)

    storage_key: str | None = None
    safe_name: str | None = None
    content_hash: str | None = None
    preview_text: str | None = None

    if file_bytes is not None and filename:
        safe_name, fmt, content_hash = validate_uploaded_file(
            filename,
            file_bytes,
            allowed_formats=frozenset({"docx", "md"}),
        )
        extraction = extract_document("proposal-template", file_bytes, fmt)
        preview_text = extraction.full_text
        if storage is not None:
            storage_key = business_data_key("proposal-templates", version, safe_name)
            storage.upload_bytes(storage_key, file_bytes)

    if payload.activate:
        session.execute(
            update(ProposalTemplate)
            .where(ProposalTemplate.is_active.is_(True))
            .values(is_active=False)
        )

    tmpl = ProposalTemplate(
        name=payload.name.strip(),
        version=version,
        is_active=payload.activate,
        sections=sections,
        original_filename=safe_name,
        storage_key=storage_key,
        content_hash=content_hash,
        preview_text=preview_text,
    )
    session.add(tmpl)
    session.flush()
    return tmpl


def activate_proposal_template(
    session: Session,
    template_id: UUID,
    *,
    actor: str | None = None,
    settings: Settings | None = None,
    oidc_claims: Mapping[str, Any] | None = None,
) -> ProposalTemplate:
    """Activate a proposal template version and deactivate others."""
    require_role(
        actor,
        allowed_roles=ADMIN_ROLES,
        settings=settings,
        oidc_claims=oidc_claims,
        resource_name="proposal template activation",
    )
    tmpl = session.get(ProposalTemplate, template_id)
    if tmpl is None:
        raise LookupError(f"Proposal template '{template_id}' not found.")
    session.execute(
        update(ProposalTemplate).where(ProposalTemplate.id != tmpl.id).values(is_active=False)
    )
    tmpl.is_active = True
    session.flush()
    return tmpl


def list_proposal_templates(session: Session) -> list[ProposalTemplate]:
    """Return all proposal templates ordered by newest version first."""
    return list(
        session.scalars(select(ProposalTemplate).order_by(ProposalTemplate.version.desc())).all()
    )
