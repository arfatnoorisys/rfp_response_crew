"""Page 6: Proposal Template Management."""

from __future__ import annotations

from uuid import UUID

import streamlit as st

from src.database.session import session_scope
from src.schemas.knowledge import DEFAULT_PROPOSAL_SECTIONS, ProposalTemplateCreate
from src.services.auth_service import ADMIN_ROLES
from src.services.business_config import (
    activate_proposal_template,
    create_proposal_template,
    list_proposal_templates,
)
from src.ui.context import (
    format_ui_error,
    get_cached_settings,
    is_database_configured,
    require_role_auth,
    run_db_or_stop,
    try_get_storage,
)

st.caption("Upload, preview, activate, and version the fixed-section proposal template.")

settings = get_cached_settings()
auth_ctx, oidc_claims = require_role_auth(
    settings,
    allowed_roles=ADMIN_ROLES,
    resource_label="Proposal Templates",
)
if not is_database_configured(settings):
    st.warning("Database is not configured (`DATABASE_URL`).", icon=":material/database:")
    st.stop()

storage, _ = try_get_storage(settings)

with st.form("proposal_template_form", enter_to_submit=False):
    name = st.text_input("Template name", value="Noorisys Standard Proposal")
    sections_raw = st.text_area(
        "Fixed sections (one per line)",
        value="\n".join(DEFAULT_PROPOSAL_SECTIONS),
        height=210,
    )
    uploaded = st.file_uploader("Optional DOCX/Markdown template file", type=["docx", "md"])
    activate_now = st.checkbox("Activate this version", value=True)
    submitted = st.form_submit_button(
        "Save proposal template", type="primary", icon=":material/save:"
    )

if submitted:
    try:
        sections = [line.strip() for line in sections_raw.splitlines() if line.strip()]
        payload = ProposalTemplateCreate(name=name, sections=sections, activate=activate_now)
        with session_scope() as session:
            tmpl = create_proposal_template(
                session,
                payload,
                filename=uploaded.name if uploaded else None,
                file_bytes=uploaded.getvalue() if uploaded else None,
                storage=storage,
                actor=auth_ctx.actor,
                settings=settings,
                oidc_claims=oidc_claims,
            )
        st.success(f"Saved proposal template **{tmpl.name}** v{tmpl.version}.")
        st.rerun()
    except Exception as exc:
        st.error(f"Could not save proposal template: {format_ui_error(exc)}")

templates = run_db_or_stop(list_proposal_templates)

if templates:
    st.subheader("Template versions")
    for tmpl in templates:
        title = f"{tmpl.name} · v{tmpl.version}" + (" · Active" if tmpl.is_active else "")
        with st.expander(title, expanded=tmpl.is_active):
            st.write("**Sections:**", ", ".join(tmpl.sections))
            if tmpl.original_filename:
                st.caption(f"Source file: `{tmpl.original_filename}`")
            if tmpl.preview_text:
                st.text(tmpl.preview_text)
            if not tmpl.is_active:
                if st.button("Activate", key=f"activate_prop_{tmpl.id}"):
                    try:
                        with session_scope() as session:
                            activate_proposal_template(
                                session,
                                UUID(str(tmpl.id)),
                                actor=auth_ctx.actor,
                                settings=settings,
                                oidc_claims=oidc_claims,
                            )
                        st.rerun()
                    except Exception as exc:
                        st.error(format_ui_error(exc))
