"""Live smoke tests for Gemini and Cloudflare Workers AI (skipped when credentials are absent)."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from src.config import get_settings
from src.providers import CloudflareProvider, GeminiProvider, LLMRequest


class _SmokeCheck(BaseModel):
    ok: bool
    provider: str


def test_gemini_live_smoke() -> None:
    """Verify Gemini text and structured output when GOOGLE_API_KEY is configured."""
    settings = get_settings()
    if not settings.google_api_key or not settings.google_api_key.get_secret_value():
        pytest.skip("GOOGLE_API_KEY is not configured.")

    provider = GeminiProvider(api_key=settings.google_api_key.get_secret_value())
    text_resp = provider.generate(
        LLMRequest(
            system_prompt="Reply with one short word.",
            user_prompt="Say ready.",
            max_tokens=32,
        )
    )
    assert text_resp.provider == "gemini"
    assert text_resp.content.strip() != ""

    struct_resp = provider.generate(
        LLMRequest(
            user_prompt='Return JSON with ok=true and provider="gemini".',
            response_schema=_SmokeCheck,
            max_tokens=512,
        )
    )
    assert isinstance(struct_resp.structured_output, _SmokeCheck)
    assert struct_resp.structured_output.ok is True


def test_cloudflare_live_smoke() -> None:
    """Verify Cloudflare Workers AI text and structured output when credentials are configured."""
    settings = get_settings()
    if (
        not settings.cloudflare_api_token
        or not settings.cloudflare_api_token.get_secret_value()
        or not settings.cloudflare_account_id
    ):
        pytest.skip("Cloudflare credentials are not configured.")

    provider = CloudflareProvider(
        api_token=settings.cloudflare_api_token.get_secret_value(),
        account_id=settings.cloudflare_account_id,
    )
    text_resp = provider.generate(
        LLMRequest(
            system_prompt="Reply with one short word.",
            user_prompt="Say ready.",
            max_tokens=32,
        )
    )
    assert text_resp.provider == "cloudflare"
    assert text_resp.content.strip() != ""

    struct_resp = provider.generate(
        LLMRequest(
            user_prompt='Return JSON with ok=true and provider="cloudflare".',
            response_schema=_SmokeCheck,
            max_tokens=64,
        )
    )
    assert isinstance(struct_resp.structured_output, _SmokeCheck)
    assert struct_resp.structured_output.ok is True
