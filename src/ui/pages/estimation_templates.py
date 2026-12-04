"""Page 5: Estimation Template Management."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pandas as pd
import streamlit as st

from src.database.session import session_scope
from src.schemas.knowledge import EstimationTemplateCreate, EstimationTemplateItem
from src.services.auth_service import ADMIN_ROLES
from src.services.business_config import (
    activate_estimation_template,
    compute_deterministic_estimate,
    create_estimation_template,
    list_estimation_templates,
    list_rate_cards,
)
from src.ui.context import (
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_role_auth,
    run_db_or_stop,
    try_get_storage,
)

st.caption("Configure versioned Modules × Roles × Hours + Contingency estimation templates.")

settings = get_cached_settings()
auth_ctx, oidc_claims = require_role_auth(
    settings,
    allowed_roles=ADMIN_ROLES,
    resource_label="Estimation Templates",
)
if not is_database_configured(settings):
    st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
    st.stop()

storage, _ = try_get_storage(settings)

rate_cards, templates = run_db_or_stop(lambda s: (list_rate_cards(s), list_estimation_templates(s)))
active_card = next((c for c in rate_cards if c.is_active), None)

rate_map: dict[str, Decimal] = {}
if active_card:
    rate_map = {
        e["role"]: Decimal(str(e["hourly_rate_usd"]))
        for e in active_card.entries
        if e.get("active", True)
    }

with st.container(border=True):
    st.subheader("Create estimation template version")
    c1, c2, c3 = st.columns([2, 1, 1])
    tmpl_name = c1.text_input("Template name", value="Standard Software Delivery")
    contingency = c2.number_input("Contingency (%)", min_value=0.0, max_value=100.0, value=15.0)
    activate_now = c3.checkbox("Activate immediately", value=True)

    default_rows = pd.DataFrame(
        [
            {
                "Module": "Discovery & Architecture",
                "Role": "Tech Lead",
                "Estimated Hours": 40.0,
                "Assumptions": "Requirements & design",
            },
            {
                "Module": "Core Backend",
                "Role": "Senior Developer",
                "Estimated Hours": 120.0,
                "Assumptions": "API & database",
            },
            {
                "Module": "QA & Testing",
                "Role": "QA Engineer",
                "Estimated Hours": 60.0,
                "Assumptions": "Automated & UAT",
            },
        ]
    )
    edited = st.data_editor(
        default_rows,
        num_rows="dynamic",
        column_config={
            "Module": st.column_config.TextColumn("Module", required=True),
            "Role": st.column_config.TextColumn("Role", required=True),
            "Estimated Hours": st.column_config.NumberColumn(
                "Estimated Hours", min_value=0.0, required=True
            ),
            "Assumptions": st.column_config.TextColumn("Assumptions"),
        },
        hide_index=True,
        key="est_template_editor",
    )

    items: list[EstimationTemplateItem] = []
    row_parse_error: str | None = None
    for _, r in edited.iterrows():
        raw_mod = r.get("Module")
        raw_role = r.get("Role")
        raw_hrs = r.get("Estimated Hours")
        raw_assump = r.get("Assumptions")
        if pd.isna(raw_mod) or not str(raw_mod).strip():
            continue
        if pd.isna(raw_role) or not str(raw_role).strip():
            continue
        if pd.isna(raw_hrs):
            row_parse_error = f"Missing estimated hours for module '{raw_mod}'."
            break
        items.append(
            EstimationTemplateItem(
                module=str(raw_mod).strip(),
                role=str(raw_role).strip(),
                estimated_hours=Decimal(str(raw_hrs)),
                assumptions="" if pd.isna(raw_assump) else str(raw_assump),
            )
        )

    if row_parse_error:
        st.warning(row_parse_error)
    elif items and rate_map and active_card is not None:
        preview = compute_deterministic_estimate(items, Decimal(str(contingency)), rate_map)
        st.caption(
            f"Deterministic preview (using active Rate Card v{active_card.version}): "
            f"{preview['total_hours']} hrs · Base ${preview['base_cost_usd']} + "
            f"Contingency ${preview['contingency_usd']} = **Total ${preview['total_cost_usd']}**"
        )

    if st.button("Save estimation template", type="primary", icon=":material/save:"):
        try:
            if row_parse_error:
                raise ValueError(row_parse_error)
            if not items:
                raise ValueError("Add at least one valid module/role row before saving.")
            payload = EstimationTemplateCreate(
                name=tmpl_name,
                contingency_pct=Decimal(str(contingency)),
                items=items,
                activate=activate_now,
            )
            with session_scope() as session:
                saved = create_estimation_template(
                    session,
                    payload,
                    storage=storage,
                    actor=auth_ctx.actor,
                    settings=settings,
                    oidc_claims=oidc_claims,
                )
            st.success(f"Saved estimation template **{saved.name}** v{saved.version}.")
            st.rerun()
        except Exception as exc:
            st.error(f"Could not save estimation template: {format_ui_error(exc)}")

if templates:
    st.subheader("Existing templates")
    for tmpl in templates:
        label = f"{tmpl.name} · v{tmpl.version} · Contingency {tmpl.contingency_pct}%"
        if tmpl.is_active:
            label += " · Active"
        with st.expander(label, expanded=tmpl.is_active):
            st.dataframe(
                pd.DataFrame(tmpl.items),
                hide_index=True,
                alt=f"Estimation template {tmpl.name}",
            )
            if not tmpl.is_active:
                if st.button("Activate", key=f"activate_est_{tmpl.id}"):
                    try:
                        with session_scope() as session:
                            activate_estimation_template(
                                session,
                                UUID(str(tmpl.id)),
                                actor=auth_ctx.actor,
                                settings=settings,
                                oidc_claims=oidc_claims,
                            )
                        st.rerun()
                    except Exception as exc:
                        st.error(format_ui_error(exc))
