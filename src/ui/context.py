"""Shared UI dependency helpers with safe error handling and graceful degradation."""

from __future__ import annotations

import hmac
from collections.abc import Callable, Mapping
from typing import Any

import streamlit as st
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from src.config import Settings, get_settings
from src.database.session import session_scope
from src.observability.langfuse_client import redact_string
from src.providers.base import (
    ProviderAuthError,
    ProviderError,
    ProviderNetworkError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from src.providers.embeddings import GeminiEmbeddingProvider
from src.services.auth_service import (
    BENCHMARK_ROLES,
    AuthContext,
    AuthorizationError,
    Role,
    require_role,
    resolve_auth_context,
)
from src.services.document_pipeline import DocumentPipelineService
from src.services.retrieval import RetrievalService
from src.storage.s3 import S3Storage

DATE_FORMAT = "DD/MM/YYYY"
LANGUAGE_OPTIONS: list[str] = ["en", "fr"]
LANGUAGE_LABELS: dict[str, str] = {"en": "English", "fr": "French"}
_DEV_AUTH_SESSION_KEY = "dev_signed_in_actor"


def _is_dev_password_auth_configured(settings: Settings) -> bool:
    return (
        settings.app_env == "development"
        and bool((settings.dev_auth_email or "").strip())
        and settings.dev_auth_password is not None
        and bool(settings.dev_auth_password.get_secret_value())
    )


def verify_dev_credentials(email: str, password: str, settings: Settings) -> bool:
    """Verify email/password against .env dev credentials in development mode only."""
    if not _is_dev_password_auth_configured(settings) or settings.dev_auth_password is None:
        return False
    expected_email = (settings.dev_auth_email or "").strip().lower()
    expected_password = settings.dev_auth_password.get_secret_value()
    return hmac.compare_digest(email.strip().lower(), expected_email) and hmac.compare_digest(
        password, expected_password
    )


def get_dev_signed_in_actor(settings: Settings | None = None) -> str | None:
    """Return signed-in dev actor from session state when dev password auth is enabled."""
    active = settings or get_cached_settings()
    if not _is_dev_password_auth_configured(active):
        return None
    actor = st.session_state.get(_DEV_AUTH_SESSION_KEY)
    if isinstance(actor, str) and actor.strip():
        return actor.strip()
    return None


def render_dev_auth_sidebar(settings: Settings | None = None) -> None:
    """Render a sidebar Sign in / Sign out control backed by .env in development mode."""
    active = settings or get_cached_settings()
    if not _is_dev_password_auth_configured(active):
        return
    if getattr(getattr(st, "user", None), "is_logged_in", None) is True:
        return

    actor = get_dev_signed_in_actor(active)
    if actor:
        st.sidebar.caption(f"Signed in: `{actor}`")
        if st.sidebar.button(
            "Sign out",
            icon=":material/logout:",
            key="dev_auth_signout_btn",
            width="stretch",
        ):
            st.session_state.pop(_DEV_AUTH_SESSION_KEY, None)
            st.rerun()
        return

    with st.sidebar.popover("Sign in", icon=":material/login:", width="stretch"):
        with st.form("dev_auth_signin_form", enter_to_submit=False):
            email_input = st.text_input("Email", key="dev_auth_email_input")
            password_input = st.text_input(
                "Password", type="password", key="dev_auth_password_input"
            )
            submitted = st.form_submit_button("Sign in", type="primary", width="stretch")
        if submitted:
            if verify_dev_credentials(email_input, password_input, active):
                st.session_state[_DEV_AUTH_SESSION_KEY] = email_input.strip()
                st.rerun()
            else:
                st.error("Invalid email or password.")


def format_language(code: str) -> str:
    """Return human-readable language label while preserving internal codes."""
    return LANGUAGE_LABELS.get(code, code)


def require_production_auth(
    settings: Settings | None = None,
    *,
    resource_label: str = "this area",
) -> str | None:
    """Enforce fail-closed OIDC authentication in production while preserving dev mode."""
    active = settings or get_cached_settings()
    user_obj = getattr(st, "user", None)
    user_logged_in = getattr(user_obj, "is_logged_in", None)

    if user_logged_in is False:
        st.info(f"Sign in to access {resource_label}.")
        if hasattr(st, "login"):
            st.button("Sign in", on_click=st.login, type="primary")
        st.stop()
        return None

    if active.app_env != "development" and user_logged_in is not True:
        st.error(
            f"{resource_label} requires authentication in {active.app_env}. "
            "Configure Streamlit OIDC before enabling access.",
            icon=":material/lock:",
        )
        st.stop()
        return None

    if user_logged_in is True:
        identity = (
            getattr(user_obj, "email", None)
            or getattr(user_obj, "sub", None)
            or getattr(user_obj, "name", None)
        )
        if identity and str(identity).strip():
            return str(identity).strip()
        if active.app_env != "development":
            st.error(
                f"{resource_label} requires a verified user claim (email, sub, or name).",
                icon=":material/lock:",
            )
            st.stop()
            return None
        return "dev-authenticated"
    return get_dev_signed_in_actor(active)


def get_oidc_claims() -> Mapping[str, Any] | None:
    """Return trusted OIDC claims from st.user when logged in."""
    user_obj = getattr(st, "user", None)
    if getattr(user_obj, "is_logged_in", None) is not True:
        return None
    if isinstance(user_obj, Mapping):
        return user_obj
    try:
        return dict(vars(user_obj))
    except TypeError:
        return None


def require_role_auth(
    settings: Settings | None = None,
    *,
    allowed_roles: frozenset[Role],
    resource_label: str = "this area",
) -> tuple[AuthContext, Mapping[str, Any] | None]:
    """Enforce OIDC authentication + server-side RBAC in Streamlit pages."""
    active = settings or get_cached_settings()
    actor = require_production_auth(active, resource_label=resource_label)
    claims = get_oidc_claims()
    try:
        ctx = require_role(
            actor,
            allowed_roles=allowed_roles,
            settings=active,
            oidc_claims=claims,
            resource_name=resource_label,
        )
    except AuthorizationError as exc:
        st.error(str(exc), icon=":material/lock:")
        st.stop()
        raise  # unreachable in Streamlit; satisfies static analysis
    return ctx, claims


def get_current_auth_context(settings: Settings | None = None) -> AuthContext:
    """Resolve current user's AuthContext without halting the page."""
    active = settings or get_cached_settings()
    user_obj = getattr(st, "user", None)
    actor: str | None = None
    if getattr(user_obj, "is_logged_in", None) is True:
        raw_id = (
            getattr(user_obj, "email", None)
            or getattr(user_obj, "sub", None)
            or getattr(user_obj, "name", None)
        )
        if raw_id and str(raw_id).strip():
            actor = str(raw_id).strip()
    if actor is None:
        actor = get_dev_signed_in_actor(active)
    claims = get_oidc_claims()
    return resolve_auth_context(actor, settings=active, oidc_claims=claims)


def has_admin_or_evaluator_access(settings: Settings | None = None) -> bool:
    """Return True when the current user may view Administration pages or diagnostics."""
    active = settings or get_cached_settings()
    ctx = get_current_auth_context(active)
    if not ctx.is_authenticated and active.app_env == "development":
        admins = (active.admin_users or "").strip()
        evaluators = (active.evaluator_users or "").strip()
        return not admins and not evaluators
    return bool(ctx.roles & BENCHMARK_ROLES)


@st.cache_resource(max_entries=1)
def get_cached_settings() -> Settings:
    """Return cached application Settings."""
    return get_settings()


def format_ui_error(exc: Exception) -> str:
    """Convert internal exceptions into safe, actionable UI messages without leaking SQL/secrets."""
    msg = str(exc)
    lower = msg.lower()
    if isinstance(exc, ProgrammingError) or "undefinedcolumn" in lower or "undefinedtable" in lower:
        return (
            "Database schema is out of date or missing tables/columns. "
            "Run `uv run alembic upgrade head` and reload."
        )
    if isinstance(exc, OperationalError) or "getaddrinfo" in lower or "connection" in lower:
        return "Could not connect to the database. Verify `DATABASE_URL` and network access."
    if "invalid transaction is rolled back" in lower or "8s2b" in lower:
        return "The database transaction was interrupted and rolled back. Please try again."
    if "nosuchbucket" in lower:
        return (
            "S3 bucket does not exist. Create the configured bucket or check "
            "`S3_BUCKET_NAME` in `.env`."
        )
    if "accessdenied" in lower or "invalidaccesskeyid" in lower or "signaturedoesnotmatch" in lower:
        return "S3 authentication failed. Check `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY`."
    if isinstance(exc, ProviderRateLimitError) or "429" in lower or "resource_exhausted" in lower:
        return (
            "The AI service is temporarily rate-limited (HTTP 429). Wait a moment and retry; "
            "completed steps are saved and will not be re-run."
        )
    if isinstance(exc, ProviderTimeoutError):
        return "The AI service request timed out. Please retry; completed steps are saved."
    if isinstance(exc, ProviderAuthError):
        return "AI provider authentication failed. Check the configured API credentials."
    if isinstance(exc, ProviderNetworkError) or "503" in lower or "unavailable" in lower:
        if "503" in lower or "unavailable" in lower or "high demand" in lower:
            return (
                "The AI model is temporarily experiencing high demand (HTTP 503). Automatic "
                "retries were attempted—please wait a moment and try again; completed steps are "
                "saved."
            )
        return (
            "A temporary AI service connection error occurred. Automatic retries were attempted—"
            "please try again in a moment; completed steps are saved."
        )
    if isinstance(exc, ProviderError):
        return (
            "The AI provider could not complete this request. Please try again or inspect "
            "System Diagnostics."
        )
    settings = get_cached_settings()
    if settings.app_env in {"staging", "production"}:
        return f"Unexpected error ({type(exc).__name__})."
    sanitized = redact_string(msg.splitlines()[0][:300]) if msg else type(exc).__name__
    return sanitized


def run_db_or_stop[T](fn: Callable[[Session], T]) -> T:
    """Execute a read/write DB callback inside session_scope, stopping cleanly on error."""
    try:
        with session_scope() as session:
            return fn(session)
    except Exception as exc:
        st.error(format_ui_error(exc), icon=":material/error:")
        st.stop()


def try_get_storage(settings: Settings | None = None) -> tuple[S3Storage | None, str | None]:
    """Return (S3Storage, None) or (None, error_message) without exposing credentials."""
    active = settings or get_cached_settings()
    try:
        return S3Storage(active), None
    except Exception as exc:
        return None, format_ui_error(exc)


def try_get_pipeline(
    settings: Settings | None = None,
) -> tuple[DocumentPipelineService | None, str | None]:
    """Return (DocumentPipelineService, None) or (None, error_message)."""
    active = settings or get_cached_settings()
    storage, err = try_get_storage(active)
    if storage is None:
        return None, err
    embedder = GeminiEmbeddingProvider.from_settings(active)
    return DocumentPipelineService(storage=storage, embedder=embedder, settings=active), None


def get_retrieval_service(settings: Settings | None = None) -> RetrievalService:
    """Return RetrievalService configured from application Settings."""
    active = settings or get_cached_settings()
    return RetrievalService(settings=active)


def is_database_configured(settings: Settings | None = None) -> bool:
    """Return True when DATABASE_URL is configured."""
    active = settings or get_cached_settings()
    return bool(active.database_url and active.database_url.get_secret_value().strip())
