"""Unit tests for Gemini and Cloudflare provider adapters (mocked)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from src.providers import (
    CloudflareProvider,
    GeminiProvider,
    LLMProvider,
    LLMRequest,
    ProviderAuthError,
    ProviderNetworkError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
)


class _SampleOutput(BaseModel):
    title: str
    mandatory: bool


class _FakeGeminiClient:
    def __init__(
        self, *, response: Any = None, structured_result: Any = None, error: Exception | None = None
    ) -> None:
        self._response = response
        self._structured_result = structured_result
        self._error = error
        self.invoked_messages: list[Any] = []

    def invoke(self, messages: list[Any]) -> Any:
        self.invoked_messages = messages
        if self._error is not None:
            raise self._error
        return self._response

    def with_structured_output(
        self, schema: type[BaseModel], include_raw: bool = False
    ) -> _FakeGeminiClient:
        assert include_raw is True
        return (
            _FakeGeminiClient(
                structured_result=self._structured_result,
                error=self._error,
            )
            if self._structured_result is None and self._error is not None
            else _FakeStructuredRunnable(self._structured_result)
        )


class _FakeStructuredRunnable:
    def __init__(self, result: Any) -> None:
        self._result = result

    def invoke(self, messages: list[Any]) -> Any:
        return self._result


def test_providers_satisfy_protocol() -> None:
    """Both adapters satisfy the runtime-checkable LLMProvider protocol."""
    assert isinstance(GeminiProvider(api_key="k"), LLMProvider)
    assert isinstance(CloudflareProvider(api_token="t", account_id="a"), LLMProvider)


def test_gemini_text_generation_normalizes_usage() -> None:
    """GeminiProvider returns normalized text and token usage."""
    fake_msg = SimpleNamespace(
        content="Hello from Gemini",
        usage_metadata={"input_tokens": 12, "output_tokens": 5, "total_tokens": 17},
    )
    provider = GeminiProvider(
        api_key="test-key",
        client_factory=lambda **_: _FakeGeminiClient(response=fake_msg),
    )

    resp = provider.generate(LLMRequest(system_prompt="Be concise.", user_prompt="Say hi"))

    assert resp.provider == "gemini"
    assert resp.model == "gemini-2.5-flash"
    assert resp.content == "Hello from Gemini"
    assert resp.usage.input_tokens == 12
    assert resp.usage.output_tokens == 5
    assert resp.usage.total_tokens == 17


def test_gemini_structured_output_validates_pydantic() -> None:
    """GeminiProvider extracts and validates Pydantic structured output."""
    parsed = _SampleOutput(title="ISO 27001", mandatory=True)
    raw = SimpleNamespace(
        content='{"title": "ISO 27001", "mandatory": true}',
        usage_metadata={"input_tokens": 20, "output_tokens": 8, "total_tokens": 28},
    )
    provider = GeminiProvider(
        api_key="test-key",
        client_factory=lambda **_: _FakeGeminiClient(
            structured_result={"parsed": parsed, "raw": raw, "parsing_error": None}
        ),
    )

    resp = provider.generate(
        LLMRequest(user_prompt="Extract requirement", response_schema=_SampleOutput)
    )

    assert resp.structured_output == parsed
    assert resp.usage.total_tokens == 28


def test_gemini_structured_output_parsing_error_raises() -> None:
    """GeminiProvider raises ProviderResponseError on structured parsing failure."""
    provider = GeminiProvider(
        api_key="test-key",
        client_factory=lambda **_: _FakeGeminiClient(
            structured_result={"parsed": None, "raw": None, "parsing_error": ValueError("bad json")}
        ),
    )

    with pytest.raises(ProviderResponseError):
        provider.generate(LLMRequest(user_prompt="Extract", response_schema=_SampleOutput))


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (TimeoutError("deadline"), ProviderTimeoutError),
        (RuntimeError("401 API_KEY_INVALID"), ProviderAuthError),
        (RuntimeError("429 ResourceExhausted"), ProviderRateLimitError),
        (ConnectionError("reset"), ProviderNetworkError),
    ],
)
def test_gemini_error_mapping(exc: Exception, expected: type[Exception]) -> None:
    """GeminiProvider maps SDK/HTTP errors to normalized ProviderError subclasses."""
    provider = GeminiProvider(
        api_key="test-key",
        client_factory=lambda **_: _FakeGeminiClient(error=exc),
    )
    with pytest.raises(expected):
        provider.generate(LLMRequest(user_prompt="Hi"))


def test_gemini_missing_credentials_raises_auth_error() -> None:
    """Missing GOOGLE_API_KEY raises ProviderAuthError without calling SDK."""
    provider = GeminiProvider(api_key=None)
    with pytest.raises(ProviderAuthError):
        provider.generate(LLMRequest(user_prompt="Hi"))


def _mock_cf_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_cloudflare_text_and_structured_output() -> None:
    """CloudflareProvider handles text and JSON-schema structured output."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer cf-token"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"title": "GDPR", "mandatory": true}'}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 9, "total_tokens": 24},
            },
        )

    provider = CloudflareProvider(
        api_token="cf-token",
        account_id="acct-123",
        http_client=_mock_cf_client(handler),
    )

    resp = provider.generate(
        LLMRequest(
            system_prompt="Extract JSON",
            user_prompt="GDPR compliance",
            response_schema=_SampleOutput,
        )
    )

    assert resp.provider == "cloudflare"
    assert resp.structured_output == _SampleOutput(title="GDPR", mandatory=True)
    assert resp.usage.input_tokens == 15
    assert resp.usage.output_tokens == 9
    assert resp.usage.total_tokens == 24


def test_cloudflare_invalid_structured_json_raises() -> None:
    """CloudflareProvider raises ProviderResponseError when JSON fails Pydantic validation."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "not valid json"}}]},
        )

    provider = CloudflareProvider(
        api_token="cf-token",
        account_id="acct-123",
        http_client=_mock_cf_client(handler),
    )

    with pytest.raises(ProviderResponseError):
        provider.generate(LLMRequest(user_prompt="Extract", response_schema=_SampleOutput))


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, ProviderAuthError),
        (403, ProviderAuthError),
        (429, ProviderRateLimitError),
        (503, ProviderNetworkError),
        (400, ProviderResponseError),
    ],
)
def test_cloudflare_http_error_mapping(status_code: int, expected: type[Exception]) -> None:
    """CloudflareProvider maps HTTP status codes to normalized ProviderError subclasses."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="error")

    provider = CloudflareProvider(
        api_token="cf-token",
        account_id="acct-123",
        http_client=_mock_cf_client(handler),
    )

    with pytest.raises(expected):
        provider.generate(LLMRequest(user_prompt="Hi"))


def test_cloudflare_missing_credentials_raises_auth_error() -> None:
    """Missing Cloudflare credentials raise ProviderAuthError."""
    provider = CloudflareProvider(api_token=None, account_id=None)
    with pytest.raises(ProviderAuthError):
        provider.generate(LLMRequest(user_prompt="Hi"))


def test_cloudflare_invalid_account_id_raises_auth_error() -> None:
    """Invalid account_id format is rejected before constructing API URL."""
    provider = CloudflareProvider(api_token="cf-token", account_id="../evil")
    with pytest.raises(ProviderAuthError, match="invalid format"):
        provider.generate(LLMRequest(user_prompt="Hi"))


def test_gemini_503_unavailable_retries_with_backoff_and_traces_langfuse() -> None:
    """503 UNAVAILABLE triggers exponential backoff + jitter and records Langfuse retry metadata."""
    from unittest.mock import MagicMock
    from uuid import uuid4

    from src.providers.base import LLMResponse
    from src.providers.gemini import _map_gemini_error
    from src.providers.router import ProviderRouter

    mapped = _map_gemini_error(
        RuntimeError(
            "503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently "
            "experiencing high demand.', 'status': 'UNAVAILABLE'}}"
        )
    )
    assert isinstance(mapped, ProviderNetworkError)
    assert mapped.retryable is True

    class _FlakyProvider:
        provider_name = "gemini"

        def __init__(self) -> None:
            self.calls = 0

        def generate(self, request: LLMRequest) -> LLMResponse:
            self.calls += 1
            if self.calls < 3:
                raise mapped
            return LLMResponse(provider="gemini", model="gemini-2.5-flash", content="ok")

    sleeps: list[float] = []
    lf_gen = MagicMock()
    lf_client = MagicMock()
    lf_client.start_as_current_observation.return_value.__enter__.return_value = lf_gen

    router = ProviderRouter(
        providers={"gemini": _FlakyProvider()},
        max_retries=3,
        retry_backoff_seconds=1.0,
        sleep_fn=sleeps.append,
        langfuse_client=lf_client,
    )
    resp = router.invoke("writer", LLMRequest(user_prompt="Draft"), run_id=uuid4())
    assert resp.content == "ok"
    assert len(sleeps) == 2
    assert 0.75 <= sleeps[0] <= 1.25
    assert 1.5 <= sleeps[1] <= 2.5

    update_kwargs = lf_gen.update.call_args.kwargs
    assert update_kwargs["metadata"]["retry_count"] == 2
    assert len(update_kwargs["metadata"]["retry_events"]) == 2
    assert update_kwargs["metadata"]["retry_events"][0]["status_code"] == 503


def test_router_503_exhausted_records_http_status_in_langfuse() -> None:
    """Exhausted 503 retries record ERROR level, http_status=503, and retry_events in Langfuse."""
    from unittest.mock import MagicMock
    from uuid import uuid4

    from src.providers.base import LLMResponse
    from src.providers.router import ProviderRouter

    class _Always503:
        provider_name = "gemini"

        def generate(self, request: LLMRequest) -> LLMResponse:
            raise ProviderNetworkError("503 UNAVAILABLE", provider="gemini")

    lf_gen = MagicMock()
    lf_client = MagicMock()
    lf_client.start_as_current_observation.return_value.__enter__.return_value = lf_gen

    router = ProviderRouter(
        providers={"gemini": _Always503()},
        max_retries=2,
        retry_backoff_seconds=0.1,
        sleep_fn=lambda _s: None,
        langfuse_client=lf_client,
    )
    with pytest.raises(ProviderNetworkError):
        router.invoke("writer", LLMRequest(user_prompt="Draft"), run_id=uuid4())

    err_kwargs = lf_gen.update.call_args.kwargs
    assert err_kwargs["level"] == "ERROR"
    assert err_kwargs["status_message"] == "ProviderNetworkError (503)"
    assert err_kwargs["metadata"]["http_status"] == 503
    assert len(err_kwargs["metadata"]["retry_events"]) == 2


def test_cloudflare_strips_json_fences_and_treats_3036_as_non_retryable() -> None:
    """CloudflareProvider strips markdown fences on JSON output and fails fast on quota 3036."""
    from pydantic import BaseModel

    class _Out(BaseModel):
        answer: str

    def fenced_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '```json\n{"answer": "ok"}\n```'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            },
        )

    cf = CloudflareProvider(
        api_token="cf-token",
        account_id="acct-123",
        http_client=_mock_cf_client(fenced_handler),
    )
    res = cf.generate(LLMRequest(user_prompt="Hi", response_schema=_Out))
    assert isinstance(res.structured_output, _Out)
    assert res.structured_output.answer == "ok"

    def quota_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            text='{"error": {"code": 3036, "message": "daily free allocation of 10,000 neurons"}}',
        )

    cf_quota = CloudflareProvider(
        api_token="cf-token",
        account_id="acct-123",
        http_client=_mock_cf_client(quota_handler),
    )
    with pytest.raises(ProviderResponseError) as exc_info:
        cf_quota.generate(LLMRequest(user_prompt="Hi"))
    assert exc_info.value.retryable is False


def test_from_settings_enables_cloudflare_fallback_only_when_configured() -> None:
    """ProviderRouter.from_settings gates Cloudflare fallback on flag + credentials."""
    from src.config import Settings
    from src.providers.router import ProviderRouter

    s_disabled = Settings(
        _env_file=None,
        google_api_key="g-key",
        cloudflare_api_token="cf-tok",
        cloudflare_account_id="acct-1",
        enable_cloudflare_fallback=False,
    )
    assert ProviderRouter.from_settings(s_disabled)._enable_fallback is False

    s_missing_creds = Settings(
        _env_file=None,
        google_api_key="g-key",
        enable_cloudflare_fallback=True,
    )
    assert ProviderRouter.from_settings(s_missing_creds)._enable_fallback is False

    s_enabled = Settings(
        _env_file=None,
        google_api_key="g-key",
        cloudflare_api_token="cf-tok",
        cloudflare_account_id="acct-1",
        enable_cloudflare_fallback=True,
    )
    router = ProviderRouter.from_settings(s_enabled)
    assert router._enable_fallback is True
    assert router.get_route("requirements_analyst").fallback_provider == "cloudflare"
