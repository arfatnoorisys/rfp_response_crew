"""Unit tests for Phase 6 Langfuse observability, correlation, and sensitive-data exclusion."""

from __future__ import annotations

from contextlib import nullcontext
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

from pydantic import SecretStr

from src.config import Settings
from src.observability.langfuse_client import (
    check_langfuse_status,
    flush_langfuse,
    get_langfuse_client,
    get_run_trace_id,
    observe_run_stage,
    record_checkpoint_event,
    reset_langfuse_client_cache,
    sanitize_metadata,
)
from src.providers.base import LLMRequest, LLMResponse, TokenUsage
from src.providers.router import AgentRoute, ProviderRouter


def _settings(**overrides) -> Settings:
    defaults = {
        "app_env": "development",
        "langfuse_public_key": None,
        "langfuse_secret_key": None,
        "langfuse_base_url": None,
        "langfuse_host": None,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


def test_missing_and_invalid_langfuse_credentials() -> None:
    """Missing credentials or invalid URLs disable Langfuse cleanly without crashing."""
    reset_langfuse_client_cache()
    s_missing = _settings()
    assert get_langfuse_client(s_missing) is None
    status = check_langfuse_status(s_missing)
    assert status.configured is False
    assert status.authenticated is False

    s_bad_url = _settings(
        langfuse_public_key="pk-lf-test",
        langfuse_secret_key=SecretStr("sk-lf-test"),
        langfuse_base_url="not-a-url",
    )
    assert get_langfuse_client(s_bad_url) is None
    bad_status = check_langfuse_status(s_bad_url)
    assert bad_status.configured is False
    assert bad_status.authenticated is False


def test_langfuse_host_fallback_and_singleton_client() -> None:
    """LANGFUSE_HOST works when LANGFUSE_BASE_URL is unset, and client is cached."""
    reset_langfuse_client_cache()
    s = _settings(
        langfuse_public_key="pk-lf-123",
        langfuse_secret_key=SecretStr("sk-lf-secret"),
        langfuse_host="https://cloud.langfuse.com",
    )
    assert s.effective_langfuse_base_url == "https://cloud.langfuse.com"

    fake_client = MagicMock()
    fake_client.auth_check.return_value = True
    with patch("src.observability.langfuse_client.Langfuse", return_value=fake_client) as lf_cls:
        c1 = get_langfuse_client(s)
        c2 = get_langfuse_client(s)
        assert c1 is c2
        lf_cls.assert_called_once()
        status = check_langfuse_status(s)
        assert status.configured is True
        assert status.authenticated is True


def test_langfuse_auth_failure_does_not_leak_secrets() -> None:
    """Auth failure is reported clearly without exposing secret keys."""
    reset_langfuse_client_cache()
    secret_val = "sk-lf-super-secret-value"
    s = _settings(
        langfuse_public_key="pk-lf-123",
        langfuse_secret_key=SecretStr(secret_val),
        langfuse_base_url="https://cloud.langfuse.com",
    )
    fake_client = MagicMock()
    fake_client.auth_check.return_value = False
    status = check_langfuse_status(s, client=fake_client)
    assert status.configured is True
    assert status.authenticated is False
    assert secret_val not in status.status_message

    fake_client.auth_check.side_effect = RuntimeError(f"Auth error with {secret_val}")
    err_status = check_langfuse_status(s, client=fake_client)
    assert err_status.authenticated is False
    assert secret_val not in err_status.status_message


def test_deterministic_trace_id_and_flush_safety() -> None:
    """Trace IDs are deterministic per run_id across restarts, and flush never raises."""
    run_id = uuid4()
    assert get_run_trace_id(run_id) == get_run_trace_id(str(run_id))
    assert len(get_run_trace_id(run_id)) == 32

    bad_client = MagicMock()
    bad_client.flush.side_effect = RuntimeError("network down")
    flush_langfuse(bad_client)  # must not raise


def test_sensitive_data_excluded_from_metadata_and_llm_generation_trace() -> None:
    """Prompts, completions, tender text, and secrets never reach Langfuse observations."""
    sensitive_tender = "CONFIDENTIAL_TENDER_BODY_DO_NOT_EXPORT"
    sensitive_prompt = "SYSTEM_PROMPT_SECRET_INSTRUCTIONS"
    sensitive_output = "RAW_COMPLETION_REQUIREMENT_TEXT"
    secret_db = "postgresql://user:supersecret@db.example.com/app"

    cleaned = sanitize_metadata(
        {
            "run_id": "123",
            "prompt": sensitive_prompt,
            "input": sensitive_tender,
            "output": sensitive_output,
            "tender_text": sensitive_tender,
            "database_url": secret_db,
            "note": f"bad string {secret_db} sk-lf-12345",
            "workflow_stage": "analysis",
            "requirements_version": 2,
            "requirement_count": 15,
        }
    )
    serialized = str(cleaned)
    assert sensitive_tender not in serialized
    assert sensitive_prompt not in serialized
    assert sensitive_output not in serialized
    assert "supersecret" not in serialized
    assert "sk-lf-12345" not in serialized
    assert cleaned["workflow_stage"] == "analysis"
    assert cleaned["requirements_version"] == 2
    assert cleaned["requirement_count"] == 15

    # Test ProviderRouter.invoke() instrumentation
    recorded_calls: list[dict] = []
    fake_obs = MagicMock()

    class _FakeCM:
        def __init__(self, kwargs):
            recorded_calls.append(kwargs)

        def __enter__(self):
            return fake_obs

        def __exit__(self, *args):
            return False

    fake_lf = MagicMock()
    fake_lf.start_as_current_observation.side_effect = lambda **kw: _FakeCM(kw)

    provider = MagicMock()
    provider.generate.return_value = LLMResponse(
        provider="gemini",
        model="gemini-2.5-flash",
        content=sensitive_output,
        usage=TokenUsage(input_tokens=1000, output_tokens=500, total_tokens=1500),
        duration_ms=250,
    )
    router = ProviderRouter(
        providers={"gemini": provider},
        routes={"requirements_analyst": AgentRoute(provider="gemini", model="gemini-2.5-flash")},
        langfuse_client=fake_lf,
    )
    run_id = uuid4()
    with patch(
        "src.observability.langfuse_client.propagate_attributes",
        side_effect=lambda **_: nullcontext(),
    ):
        router.invoke(
            "requirements_analyst",
            LLMRequest(system_prompt=sensitive_prompt, user_prompt=sensitive_tender),
            run_id=run_id,
            step_name="analyze_requirements_batch_0",
        )

    assert len(recorded_calls) == 1
    call_kw = recorded_calls[0]
    assert call_kw["as_type"] == "generation"
    assert call_kw["trace_context"]["trace_id"] == get_run_trace_id(run_id)
    assert "input" not in call_kw
    assert "output" not in call_kw
    assert sensitive_tender not in str(call_kw)
    assert sensitive_prompt not in str(call_kw)

    fake_obs.update.assert_called_once()
    update_kw = fake_obs.update.call_args.kwargs
    assert update_kw["usage_details"] == {"input": 1000, "output": 500, "total": 1500}
    assert update_kw["cost_details"]["total"] == float(Decimal("0.001550"))
    assert sensitive_output not in str(update_kw)


def test_checkpoint_and_stage_observations_correlated_to_run_id() -> None:
    """Stage and checkpoint events share the deterministic trace_id for run_id."""
    recorded: list[dict] = []

    class _FakeCM:
        def __init__(self, kwargs):
            recorded.append(kwargs)

        def __enter__(self):
            return MagicMock()

        def __exit__(self, *args):
            return False

    fake_lf = MagicMock()
    fake_lf.start_as_current_observation.side_effect = lambda **kw: _FakeCM(kw)
    run_id = uuid4()

    with patch(
        "src.observability.langfuse_client.propagate_attributes",
        side_effect=lambda **_: nullcontext(),
    ):
        with observe_run_stage(
            fake_lf, run_id=run_id, name="requirements_analyst_stage", as_type="agent"
        ):
            pass
        record_checkpoint_event(
            fake_lf,
            run_id=run_id,
            event_name="checkpoint_1_approved",
            user_id="alice@noorisys.com",
            metadata={"requirements_version": 2},
        )

    assert len(recorded) == 2
    expected_tid = get_run_trace_id(run_id)
    assert recorded[0]["trace_context"]["trace_id"] == expected_tid
    assert recorded[1]["trace_context"]["trace_id"] == expected_tid
    assert recorded[1]["name"] == "checkpoint_1_approved"
