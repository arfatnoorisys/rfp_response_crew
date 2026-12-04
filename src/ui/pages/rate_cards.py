"""Page 4: Rate Card Management."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID

import pandas as pd
import streamlit as st

from src.database.session import session_scope
from src.schemas.knowledge import DEFAULT_RATE_CARD_ROLES, RateCardCreate, RateCardEntry
from src.services.auth_service import ADMIN_ROLES
from src.services.business_config import activate_rate_card, create_rate_card, list_rate_cards
from src.ui.context import (
    DATE_FORMAT,
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_role_auth,
    run_db_or_stop,
    try_get_storage,
)

st.caption("Manage role-based hourly USD rate cards with effective dates and versioning.")

settings = get_cached_settings()
auth_ctx, oidc_claims = require_role_auth(
    settings,
    allowed_roles=ADMIN_ROLES,
    resource_label="Rate Card Management",
)
if not is_database_configured(settings):
    st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
    st.stop()

storage, _ = try_get_storage(settings)

with st.container(border=True):
    st.subheader("Create or version rate card")
    default_df = pd.DataFrame(
        [
            {"Role": role, "Hourly Rate (USD)": 75.0, "Active": True}
            for role in DEFAULT_RATE_CARD_ROLES
        ]
    )
    edited_df = st.data_editor(
        default_df,
        num_rows="dynamic",
        column_config={
            "Role": st.column_config.TextColumn("Role", required=True),
            "Hourly Rate (USD)": st.column_config.NumberColumn(
                "Hourly Rate (USD)", min_value=0.0, format="$%.2f", required=True
            ),
            "Active": st.column_config.CheckboxColumn("Active", default=True),
        },
        hide_index=True,
        key="rate_card_editor",
    )

    c1, c2, c3 = st.columns([1, 2, 1])
    eff_date = c1.date_input(
        "Effective date", value=date.today(), format=DATE_FORMAT, key="rc_eff_date"
    )
    notes = c2.text_input("Notes (optional)", key="rc_notes")
    activate_now = c3.checkbox("Approve & activate", value=True, key="rc_activate")

    if st.button("Save rate card version", type="primary", icon=":material/save:"):
        try:
            entries: list[RateCardEntry] = []
            for _, row in edited_df.iterrows():
                raw_role = row.get("Role")
                raw_rate = row.get("Hourly Rate (USD)")
                if pd.isna(raw_role) or not str(raw_role).strip():
                    continue
                if pd.isna(raw_rate):
                    raise ValueError(f"Missing hourly rate for role '{raw_role}'.")
                entries.append(
                    RateCardEntry(
                        role=str(raw_role).strip(),
                        hourly_rate_usd=Decimal(str(raw_rate)),
                        active=True if pd.isna(row.get("Active")) else bool(row.get("Active")),
                    )
                )
            if not entries:
                raise ValueError("Add at least one valid role before saving.")
            payload = RateCardCreate(
                effective_date=eff_date,
                entries=entries,
                notes=notes.strip() or None,
                activate=activate_now,
            )
            with session_scope() as session:
                card = create_rate_card(
                    session,
                    payload,
                    storage=storage,
                    actor=auth_ctx.actor,
                    settings=settings,
                    oidc_claims=oidc_claims,
                )
            st.success(f"Saved rate card v{card.version} (`{card.status}`).")
            st.rerun()
        except Exception as exc:
            st.error(f"Could not save rate card: {format_ui_error(exc)}")

cards = run_db_or_stop(list_rate_cards)

if cards:
    st.subheader("Rate card versions")
    for card in cards:
        badge = "Active" if card.is_active else card.status
        eff_str = card.effective_date.strftime("%d/%m/%Y")
        with st.expander(
            f"Version {card.version} · Effective {eff_str} · {badge}",
            expanded=card.is_active,
        ):
            st.dataframe(
                pd.DataFrame(card.entries), hide_index=True, alt=f"Rate card v{card.version}"
            )
            if not card.is_active:
                if st.button("Activate this version", key=f"activate_rc_{card.id}"):
                    try:
                        with session_scope() as session:
                            activate_rate_card(
                                session,
                                UUID(str(card.id)),
                                actor=auth_ctx.actor,
                                settings=settings,
                                oidc_claims=oidc_claims,
                            )
                        st.rerun()
                    except Exception as exc:
                        st.error(format_ui_error(exc))
