"""Centralized Langfuse Cloud observability with strict sensitive-data exclusion."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID

from langfuse import Langfuse, propagate_attributes
from langfuse.types import TraceContext

from src.config import Settings, get_settings

_LOGGER = logging.getLogger(__name__)

_SAFE_METADATA_KEYS = frozenset(
    {
        "requirements_version",
        "requirement_count",
        "must_count",
        "should_count",
        "evidence_count",
        "matched_document_count",
        "module_count",
        "total_hours",
        "research_status",
        "estimation_status",
        "parallel_execution_status",
        "retrieval_duration_ms",
        "calculation_duration_ms",
        "rate_card_version",
        "estimation_template_version",
        "writer_status",
        "draft_version",
        "tender_language",
        "section_count",
        "missing_information_count",
        "unsupported_claims_count",
        "validation_status",
        "generation_duration_ms",
        "retry_count",
        "reused_draft",
        "review_status",
        "review_version",
        "correction_cycle",
        "overall_status",
        "critical_gaps_count",
        "warnings_count",
        "correction_requests_count",
        "proposal_version",
        "approval_decision",
        "template_version",
        "export_status",
        "file_size_bytes",
        "reused_export",
        "cost_status",
    }
)

_SENSITIVE_KEY_TOKENS = (
    "prompt",
    "tender_text",
    "proposal",
    "requirement",
    "annex",
    "excerpt",
    "password",
    "secret",
    "token",
    "api_key",
    "access_key",
    "database_url",
    "connection_string",
    "credential",
    "authorization",
    "structured_output",
)

_SECRET_VALUE_RE = re.compile(
    r"(sk-lf-[A-Za-z0-9_-]+|pk-lf-[A-Za-z0-9_-]+|AIza[0-9A-Za-z_-]{10,}|"
    r"AKIA[0-9A-Z]{16}|postgres(?:ql)?(?:\+psycopg)?://[^\s]+|"
    r"Bearer\s+[A-Za-z0-9._-]+|"
    r"(?:password|secret|api_key|token)\s*[:=]\s*[^\s,;]+)",
    re.IGNORECASE,
)


def _pseudonymize_user_id(user_id: str | None) -> str | None:
    """Hash user identifiers (e.g., emails) before exporting to Langfuse Cloud."""
    if not user_id or not user_id.strip():
        return None
    digest = sha256(user_id.strip().lower().encode("utf-8")).hexdigest()[:16]
    return f"u_{digest}"


_CLIENT_CACHE: dict[tuple[str, str, str], Langfuse] = {}


@dataclass(frozen=True, slots=True)
class LangfuseStatus:
    """Safe diagnostic status for Langfuse configuration and connectivity."""

    configured: bool
    authenticated: bool
    base_url: str | None
    status_message: str


def is_valid_http_url(url: str | None) -> bool:
    """Return True if url is a valid http(s) URL with a network host."""
    if not url:
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def redact_string(value: str) -> str:
    """Redact any accidental credential or connection-string patterns."""
    return _SECRET_VALUE_RE.sub("[REDACTED]", value)


def _is_sensitive_key(key: str) -> bool:
    lower = key.strip().lower()
    if lower in _SAFE_METADATA_KEYS:
        return False
    if lower in {"input", "output", "content", "text", "raw_text", "body"}:
        return True
    return any(tok in lower for tok in _SENSITIVE_KEY_TOKENS)


def sanitize_metadata(value: Any) -> Any:
    """Recursively strip sensitive keys and redact secret-like strings for Langfuse."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_string(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                continue
            cleaned[key_str] = sanitize_metadata(v)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_metadata(item) for item in value]
    return redact_string(str(value))


def _mask_langfuse_data(*, data: Any, **_: Any) -> Any:
    """Defense-in-depth Langfuse mask callback preventing sensitive payload export."""
    if data is None:
        return None
    if isinstance(data, Mapping):
        return sanitize_metadata(data)
    if isinstance(data, str):
        return redact_string(data)
    return "[REDACTED_NON_METADATA]"


def get_run_trace_id(run_id: UUID | str) -> str:
    """Return the deterministic 32-char W3C trace ID correlated with an RFP run."""
    return Langfuse.create_trace_id(seed=str(run_id))


def get_run_trace_url(run_id: UUID | str, settings: Settings | None = None) -> str | None:
    """Return the Langfuse trace URL for a run when base_url is configured and valid."""
    active = settings or get_settings()
    base_url = active.effective_langfuse_base_url
    if not is_valid_http_url(base_url):
        return None
    assert base_url is not None
    return f"{base_url.rstrip('/')}/trace/{get_run_trace_id(run_id)}"


def reset_langfuse_client_cache() -> None:
    """Clear the cached Langfuse client instances (primarily for tests)."""
    _CLIENT_CACHE.clear()


def get_langfuse_client(settings: Settings | None = None) -> Langfuse | None:
    """Return a cached Langfuse client, or None if tracing is not configured or invalid."""
    active = settings or get_settings()
    public_key = (active.langfuse_public_key or "").strip()
    secret_key = (
        active.langfuse_secret_key.get_secret_value().strip()
        if active.langfuse_secret_key is not None
        else ""
    )
    base_url = active.effective_langfuse_base_url

    if not public_key or not secret_key or not base_url:
        return None
    if not is_valid_http_url(base_url):
        _LOGGER.warning("Langfuse base URL is invalid; tracing disabled.")
        return None

    cache_key = (public_key, base_url, active.app_env)
    cached = _CLIENT_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        client = Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            base_url=base_url,
            environment=active.app_env,
            tracing_enabled=True,
            mask=_mask_langfuse_data,
        )
    except Exception as exc:
        _LOGGER.warning("Failed to initialize Langfuse client (%s).", type(exc).__name__)
        return None

    _CLIENT_CACHE[cache_key] = client
    return client


def check_langfuse_status(
    settings: Settings | None = None,
    *,
    client: Langfuse | None = None,
) -> LangfuseStatus:
    """Verify Langfuse configuration and live authentication without leaking secrets."""
    active = settings or get_settings()
    base_url = active.effective_langfuse_base_url
    has_pk = bool(active.langfuse_public_key and active.langfuse_public_key.strip())
    has_sk = bool(
        active.langfuse_secret_key and active.langfuse_secret_key.get_secret_value().strip()
    )

    if not (has_pk and has_sk and base_url):
        return LangfuseStatus(
            configured=False,
            authenticated=False,
            base_url=base_url,
            status_message="Langfuse credentials or base URL are not configured.",
        )
    if not is_valid_http_url(base_url):
        return LangfuseStatus(
            configured=False,
            authenticated=False,
            base_url=None,
            status_message="Langfuse base URL is invalid.",
        )

    target = client or get_langfuse_client(active)
    if target is None:
        return LangfuseStatus(
            configured=True,
            authenticated=False,
            base_url=base_url,
            status_message="Langfuse client could not be initialized.",
        )

    try:
        ok = bool(target.auth_check())
    except Exception as exc:
        return LangfuseStatus(
            configured=True,
            authenticated=False,
            base_url=base_url,
            status_message=f"Langfuse authentication check failed ({type(exc).__name__}).",
        )

    if not ok:
        return LangfuseStatus(
            configured=True,
            authenticated=False,
            base_url=base_url,
            status_message="Langfuse credentials were rejected by auth_check().",
        )

    return LangfuseStatus(
        configured=True,
        authenticated=True,
        base_url=base_url,
        status_message="Langfuse authenticated and ready.",
    )


def flush_langfuse(client: Langfuse | None = None) -> None:
    """Safely flush pending Langfuse observations without raising to callers."""
    target = client or get_langfuse_client()
    if target is None:
        return
    try:
        target.flush()
    except Exception as exc:
        _LOGGER.warning("Langfuse flush failed (%s).", type(exc).__name__)


@contextmanager
def _open_observation(
    client: Langfuse | None,
    *,
    run_id: UUID | str,
    name: str,
    as_type: Literal["span", "agent", "chain", "generation"],
    metadata: Mapping[str, Any] | None = None,
    model: str | None = None,
    trace_name: str | None = None,
    user_id: str | None = None,
    tags: list[str] | None = None,
) -> Iterator[Any]:
    """Shared context manager for starting a Langfuse observation correlated to run_id."""
    if client is None:
        yield None
        return

    trace_id = get_run_trace_id(run_id)
    safe_meta = sanitize_metadata(dict(metadata or {}))
    safe_meta["run_id"] = str(run_id)

    kwargs: dict[str, Any] = {
        "trace_context": TraceContext(trace_id=trace_id),
        "name": name,
        "as_type": as_type,
        "metadata": safe_meta,
    }
    if model is not None:
        kwargs["model"] = model

    try:
        obs_cm = client.start_as_current_observation(**kwargs)
    except Exception as exc:
        _LOGGER.warning("Langfuse observation start failed (%s).", type(exc).__name__)
        yield None
        return

    with obs_cm as observation:
        with propagate_attributes(
            session_id=str(run_id),
            trace_name=trace_name,
            user_id=_pseudonymize_user_id(user_id),
            tags=tags,
        ):
            yield observation


@contextmanager
def observe_run_stage(
    client: Langfuse | None,
    *,
    run_id: UUID | str,
    name: str,
    as_type: Literal["span", "agent", "chain"] = "span",
    metadata: Mapping[str, Any] | None = None,
    trace_name: str | None = None,
    user_id: str | None = None,
    tags: list[str] | None = None,
) -> Iterator[Any]:
    """Wrap a workflow stage in a Langfuse observation correlated to run_id."""
    with _open_observation(
        client,
        run_id=run_id,
        name=name,
        as_type=as_type,
        metadata=metadata,
        trace_name=trace_name,
        user_id=user_id,
        tags=tags,
    ) as observation:
        yield observation


@contextmanager
def observe_llm_generation(
    client: Langfuse | None,
    *,
    run_id: UUID | str,
    agent_name: str,
    step_name: str,
    model: str | None,
    provider: str,
    metadata: Mapping[str, Any] | None = None,
) -> Iterator[Any]:
    """Trace an LLM generation call without recording prompt or completion content."""
    merged_meta = dict(metadata or {})
    merged_meta.update(
        {
            "agent": agent_name,
            "step_name": step_name,
            "provider": provider,
        }
    )
    with _open_observation(
        client,
        run_id=run_id,
        name=f"{agent_name}.{step_name}",
        as_type="generation",
        metadata=merged_meta,
        model=model,
    ) as generation:
        yield generation


def record_checkpoint_event(
    client: Langfuse | None,
    *,
    run_id: UUID | str,
    event_name: str,
    metadata: Mapping[str, Any] | None = None,
    user_id: str | None = None,
    level: Literal["DEBUG", "DEFAULT", "WARNING", "ERROR"] = "DEFAULT",
    status_message: str | None = None,
) -> None:
    """Record a safe checkpoint, approval, rejection, or resume span on the run trace."""
    if client is None:
        return
    with observe_run_stage(
        client,
        run_id=run_id,
        name=event_name,
        as_type="span",
        metadata=metadata,
        user_id=user_id,
    ) as span:
        if span is not None and (level != "DEFAULT" or status_message is not None):
            span.update(
                level=level,
                status_message=redact_string(status_message) if status_message else None,
            )
