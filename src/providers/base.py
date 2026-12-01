"""Common AI provider interface, shared schemas, and error hierarchy."""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

ProviderName = Literal["gemini", "cloudflare"]


class TokenUsage(BaseModel):
    """Normalized token usage reported by an AI provider."""

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class LLMRequest(BaseModel):
    """Normalized request sent to any AI provider."""

    user_prompt: str = Field(min_length=1)
    system_prompt: str | None = None
    model: str | None = None
    response_schema: type[BaseModel] | None = None
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, gt=0)
    timeout_seconds: float = Field(default=60.0, gt=0.0)


class LLMResponse(BaseModel):
    """Normalized response returned by any AI provider."""

    provider: ProviderName
    model: str
    content: str
    structured_output: BaseModel | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    duration_ms: int = Field(default=0, ge=0)


class ProviderError(Exception):
    """Base exception for AI provider failures."""

    def __init__(self, message: str, *, provider: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable


class ProviderAuthError(ProviderError):
    """Authentication or authorization failure (permanent)."""

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=False)


class ProviderRateLimitError(ProviderError):
    """Provider rate limit or quota throttling error (transient)."""

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class ProviderTimeoutError(ProviderError):
    """Provider request timed out (transient)."""

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class ProviderNetworkError(ProviderError):
    """Transient network or upstream 5xx provider failure."""

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class ProviderResponseError(ProviderError):
    """Malformed provider payload or structured-output validation failure (permanent)."""

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=False)


class BudgetExceededError(Exception):
    """Raised when a run reaches or exceeds its configured USD budget."""


@runtime_checkable
class LLMProvider(Protocol):
    """Minimal common interface implemented by all AI provider adapters."""

    provider_name: ProviderName

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Execute a prompt and return a normalized response."""
        ...
