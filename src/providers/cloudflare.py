"""Cloudflare Workers AI provider adapter using the OpenAI-compatible REST API."""

from __future__ import annotations

import re
import time
from typing import Any

import httpx
from pydantic import ValidationError

from src.providers.base import (
    LLMRequest,
    LLMResponse,
    ProviderAuthError,
    ProviderName,
    ProviderNetworkError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    TokenUsage,
)

DEFAULT_CLOUDFLARE_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
_CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4/accounts"
_ACCOUNT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def _strip_json_fences(text: str) -> str:
    match = _CODE_FENCE_RE.match(text)
    return match.group(1) if match else text


class CloudflareProvider:
    """Cloudflare Workers AI adapter implementing the common LLMProvider protocol."""

    provider_name: ProviderName = "cloudflare"

    def __init__(
        self,
        *,
        api_token: str | None,
        account_id: str | None,
        default_model: str = DEFAULT_CLOUDFLARE_MODEL,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._api_token = api_token
        self._account_id = account_id
        self._default_model = default_model
        self._http_client = http_client

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Invoke Cloudflare Workers AI chat completions endpoint."""
        if not self._api_token or not self._account_id:
            raise ProviderAuthError(
                "CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID must be configured.",
                provider="cloudflare",
            )
        if not _ACCOUNT_ID_RE.fullmatch(self._account_id):
            raise ProviderAuthError(
                "CLOUDFLARE_ACCOUNT_ID has an invalid format.",
                provider="cloudflare",
            )

        model_name = request.model or self._default_model
        url = f"{_CLOUDFLARE_API_BASE}/{self._account_id}/ai/v1/chat/completions"

        messages: list[dict[str, str]] = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        messages.append({"role": "user", "content": request.user_prompt})

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": request.temperature,
        }
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": request.response_schema.model_json_schema(),
            }

        headers = {
            "Authorization": f"Bearer {self._api_token}",
            "Content-Type": "application/json",
        }

        start = time.monotonic()
        try:
            if self._http_client is not None:
                response = self._http_client.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=request.timeout_seconds,
                )
            else:
                with httpx.Client(timeout=request.timeout_seconds) as client:
                    response = client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                f"Cloudflare request timed out: {exc}", provider="cloudflare"
            ) from exc
        except httpx.NetworkError as exc:
            raise ProviderNetworkError(
                f"Cloudflare network error: {exc}", provider="cloudflare"
            ) from exc

        duration_ms = int((time.monotonic() - start) * 1000)

        if response.status_code in (401, 403):
            raise ProviderAuthError("Cloudflare authentication failed.", provider="cloudflare")
        if response.status_code == 429:
            body_lower = response.text.lower()
            if (
                "3036" in body_lower
                or "daily free allocation" in body_lower
                or "10,000 neurons" in body_lower
            ):
                raise ProviderResponseError(
                    "Cloudflare Workers AI daily free neuron quota exceeded (code 3036).",
                    provider="cloudflare",
                )
            raise ProviderRateLimitError("Cloudflare rate limit exceeded.", provider="cloudflare")
        if response.status_code >= 500:
            raise ProviderNetworkError(
                f"Cloudflare upstream error ({response.status_code}).",
                provider="cloudflare",
            )
        if response.status_code >= 400:
            raise ProviderResponseError(
                f"Cloudflare rejected request with HTTP {response.status_code}.",
                provider="cloudflare",
            )

        try:
            data = response.json()
            choices = data.get("choices") or []
            message = choices[0]["message"]
            content = message.get("content")
            if not isinstance(content, str):
                raise ValueError("Missing string content in Cloudflare choice message.")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderResponseError(
                f"Malformed Cloudflare response payload: {exc}",
                provider="cloudflare",
            ) from exc

        structured_output = None
        if request.response_schema is not None:
            try:
                structured_output = request.response_schema.model_validate_json(
                    _strip_json_fences(content)
                )
            except (ValidationError, ValueError) as exc:
                raise ProviderResponseError(
                    f"Cloudflare failed to produce valid {request.response_schema.__name__}: {exc}",
                    provider="cloudflare",
                ) from exc

        raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        usage = TokenUsage(
            input_tokens=raw_usage.get("prompt_tokens"),
            output_tokens=raw_usage.get("completion_tokens"),
            total_tokens=raw_usage.get("total_tokens"),
        )

        return LLMResponse(
            provider="cloudflare",
            model=model_name,
            content=content,
            structured_output=structured_output,
            usage=usage,
            duration_ms=duration_ms,
        )
