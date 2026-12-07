"""Google Gemini provider adapter built on langchain-google-genai."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, ValidationError

from src.providers.base import (
    LLMRequest,
    LLMResponse,
    ProviderAuthError,
    ProviderError,
    ProviderName,
    ProviderNetworkError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    TokenUsage,
)

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"


def _extract_usage(message: Any) -> TokenUsage:
    """Normalize LangChain usage_metadata into TokenUsage."""
    usage = getattr(message, "usage_metadata", None)
    if not isinstance(usage, dict):
        return TokenUsage()
    return TokenUsage(
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
        total_tokens=usage.get("total_tokens"),
    )


def _extract_text(content: Any) -> str:
    """Normalize AIMessage content (str or list of content parts) to text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [part.get("text", "") if isinstance(part, dict) else str(part) for part in content]
        return "".join(parts)
    return "" if content is None else str(content)


def _map_gemini_error(exc: Exception) -> ProviderError:
    """Map Google GenAI / HTTP / Pydantic exceptions to normalized ProviderError."""
    if isinstance(exc, ProviderError):
        return exc

    msg = str(exc)
    lower = msg.lower()
    exc_name = type(exc).__name__.lower()

    if (
        isinstance(exc, (TimeoutError, httpx.TimeoutException))
        or "timeout" in exc_name
        or "deadline" in lower
    ):
        return ProviderTimeoutError(f"Gemini request timed out: {msg}", provider="gemini")

    if (
        "api_key_invalid" in lower
        or "api key not valid" in lower
        or "unauthenticated" in lower
        or "permissiondenied" in exc_name
        or "401" in lower
        or "403" in lower
    ):
        return ProviderAuthError("Gemini authentication failed.", provider="gemini")

    if (
        "resourceexhausted" in exc_name
        or "429" in lower
        or "rate limit" in lower
        or "quota" in lower
    ):
        return ProviderRateLimitError(f"Gemini rate limit exceeded: {msg}", provider="gemini")

    if (
        isinstance(exc, (ConnectionError, httpx.NetworkError))
        or "unavailable" in exc_name
        or "unavailable" in lower
        or "high demand" in lower
        or "overloaded" in lower
        or "500" in lower
        or "502" in lower
        or "503" in lower
        or "504" in lower
    ):
        return ProviderNetworkError(f"Gemini transient network error: {msg}", provider="gemini")

    if isinstance(exc, ValidationError):
        return ProviderResponseError(
            f"Gemini structured output validation failed: {msg}", provider="gemini"
        )

    return ProviderResponseError(f"Gemini request failed: {msg}", provider="gemini")


class GeminiProvider:
    """Google Gemini adapter implementing the common LLMProvider protocol."""

    provider_name: ProviderName = "gemini"

    def __init__(
        self,
        *,
        api_key: str | None,
        default_model: str = DEFAULT_GEMINI_MODEL,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._api_key = api_key
        self._default_model = default_model
        self._client_factory = client_factory or ChatGoogleGenerativeAI

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Invoke Gemini for text or Pydantic structured output."""
        if not self._api_key:
            raise ProviderAuthError("GOOGLE_API_KEY is not configured.", provider="gemini")

        model_name = request.model or self._default_model
        messages: list[BaseMessage] = []
        if request.system_prompt:
            messages.append(SystemMessage(content=request.system_prompt))
        messages.append(HumanMessage(content=request.user_prompt))

        kwargs: dict[str, Any] = {
            "model": model_name,
            "google_api_key": self._api_key,
            "temperature": request.temperature,
            "timeout": request.timeout_seconds,
            # Retries are handled centrally by ProviderRouter so fallback & backoff stay uniform.
            "max_retries": 0,
        }
        if request.max_tokens is not None:
            kwargs["max_output_tokens"] = request.max_tokens

        start = time.monotonic()
        try:
            client = self._client_factory(**kwargs)
            if request.response_schema is not None:
                structured_client = client.with_structured_output(
                    request.response_schema,
                    include_raw=True,
                )
                result = structured_client.invoke(messages)
                parsed = result.get("parsed") if isinstance(result, dict) else None
                parsing_error = result.get("parsing_error") if isinstance(result, dict) else None
                raw = result.get("raw") if isinstance(result, dict) else None

                if parsing_error is not None or not isinstance(parsed, BaseModel):
                    schema_name = request.response_schema.__name__
                    raise ProviderResponseError(
                        f"Gemini failed to produce valid {schema_name}: {parsing_error}",
                        provider="gemini",
                    )

                content = _extract_text(getattr(raw, "content", None)) or parsed.model_dump_json()
                usage = _extract_usage(raw)
                structured_output: BaseModel | None = parsed
            else:
                raw_message = client.invoke(messages)
                content = _extract_text(getattr(raw_message, "content", None))
                usage = _extract_usage(raw_message)
                structured_output = None
        except Exception as exc:
            raise _map_gemini_error(exc) from exc

        duration_ms = int((time.monotonic() - start) * 1000)
        return LLMResponse(
            provider="gemini",
            model=model_name,
            content=content,
            structured_output=structured_output,
            usage=usage,
            duration_ms=duration_ms,
        )
