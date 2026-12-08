"""Central provider/model routing, bounded retries, optional fallback, and cost tracking."""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.config import Settings
from src.database.models.run_step import RunStep
from src.observability.langfuse_client import (
    get_langfuse_client,
    observe_llm_generation,
    redact_string,
)
from src.providers.base import (
    BudgetExceededError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    ProviderError,
    ProviderName,
    ProviderTimeoutError,
    TokenUsage,
)
from src.providers.cloudflare import DEFAULT_CLOUDFLARE_MODEL, CloudflareProvider
from src.providers.cost_tracker import (
    DEFAULT_MODEL_PRICING,
    DEFAULT_RUN_BUDGET_USD,
    ModelPricing,
    estimate_max_request_cost_usd,
    get_completed_step,
    get_run_total_cost,
    record_step_cost,
    reserve_budget_step,
    resolve_step_cost,
)
from src.providers.gemini import GeminiProvider

AgentName = Literal[
    "supervisor",
    "requirements_analyst",
    "researcher",
    "estimator",
    "writer",
    "compliance_reviewer",
]


class AgentRoute(BaseModel):
    """Provider and model assignment for a single agent."""

    provider: ProviderName | None = None
    model: str | None = None
    fallback_provider: ProviderName | None = None
    fallback_model: str | None = None


# Initial Phase 3 provider assignments. Supervisor is deterministic Python (no LLM).
DEFAULT_AGENT_ROUTES: dict[str, AgentRoute] = {
    "supervisor": AgentRoute(provider=None, model=None),
    "requirements_analyst": AgentRoute(
        provider="gemini",
        model="gemini-2.5-flash",
        fallback_provider="cloudflare",
        fallback_model=DEFAULT_CLOUDFLARE_MODEL,
    ),
    "researcher": AgentRoute(
        provider="gemini",
        model="gemini-2.5-flash",
        fallback_provider="cloudflare",
        fallback_model=DEFAULT_CLOUDFLARE_MODEL,
    ),
    "estimator": AgentRoute(
        provider="gemini",
        model="gemini-2.5-flash",
        fallback_provider="cloudflare",
        fallback_model=DEFAULT_CLOUDFLARE_MODEL,
    ),
    "writer": AgentRoute(
        provider="gemini",
        model="gemini-2.5-flash",
        fallback_provider="cloudflare",
        fallback_model=DEFAULT_CLOUDFLARE_MODEL,
    ),
    "compliance_reviewer": AgentRoute(
        provider="gemini",
        model="gemini-2.5-flash",
        fallback_provider="cloudflare",
        fallback_model=DEFAULT_CLOUDFLARE_MODEL,
    ),
}


_HTTP_STATUS_RE = re.compile(r"\b(429|500|502|503|504)\b")


def _extract_http_status(message: str) -> int | None:
    match = _HTTP_STATUS_RE.search(message)
    return int(match.group(1)) if match else None


class ProviderRouter:
    """Central router for agent-to-provider selection, retries, fallback, and cost recording."""

    def __init__(
        self,
        *,
        providers: Mapping[ProviderName, LLMProvider],
        routes: Mapping[str, AgentRoute] | None = None,
        pricing: Mapping[tuple[str, str], ModelPricing] | None = None,
        max_retries: int = 3,
        retry_backoff_seconds: float = 1.0,
        enable_fallback: bool = False,
        budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
        max_steps: int | None = 40,
        sleep_fn: Callable[[float], None] = time.sleep,
        langfuse_client: Any = None,
    ) -> None:
        self._providers = dict(providers)
        self._routes = dict(DEFAULT_AGENT_ROUTES)
        if routes:
            self._routes.update(routes)
        self._pricing = pricing if pricing is not None else DEFAULT_MODEL_PRICING
        self._max_retries = max(0, max_retries)
        self._retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._enable_fallback = enable_fallback
        self._budget_usd = budget_usd
        self._max_steps = max_steps
        self._sleep_fn = sleep_fn
        self._langfuse_client = langfuse_client

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        routes: Mapping[str, AgentRoute] | None = None,
        enable_fallback: bool | None = None,
        max_retries: int = 3,
        budget_usd: Decimal | None = None,
        max_steps: int | None = None,
        langfuse_client: Any = None,
    ) -> ProviderRouter:
        """Build a ProviderRouter from typed application Settings."""
        gemini_key = settings.google_api_key.get_secret_value() if settings.google_api_key else None
        cf_token = (
            settings.cloudflare_api_token.get_secret_value()
            if settings.cloudflare_api_token
            else None
        )
        resolved_fallback = (
            enable_fallback
            if enable_fallback is not None
            else bool(
                settings.enable_cloudflare_fallback and cf_token and settings.cloudflare_account_id
            )
        )
        resolved_langfuse = (
            langfuse_client if langfuse_client is not None else get_langfuse_client(settings)
        )
        return cls(
            providers={
                "gemini": GeminiProvider(api_key=gemini_key),
                "cloudflare": CloudflareProvider(
                    api_token=cf_token,
                    account_id=settings.cloudflare_account_id,
                ),
            },
            routes=routes,
            enable_fallback=resolved_fallback,
            max_retries=max_retries,
            budget_usd=budget_usd if budget_usd is not None else settings.max_run_budget_usd,
            max_steps=max_steps if max_steps is not None else settings.max_run_steps,
            langfuse_client=resolved_langfuse,
        )

    def get_route(self, agent: str) -> AgentRoute:
        """Return the configured route for an agent, validating that an LLM is assigned."""
        if agent not in self._routes:
            raise ValueError(f"Unknown agent '{agent}'.")
        route = self._routes[agent]
        if route.provider is None:
            raise ValueError(f"Agent '{agent}' uses deterministic Python logic and has no LLM.")
        return route

    def invoke(
        self,
        agent: str,
        request: LLMRequest,
        *,
        run_id: UUID | None = None,
        step_name: str | None = None,
        idempotency_key: str | None = None,
        session: Session | None = None,
        lock_budget_check: bool = True,
    ) -> LLMResponse:
        """Execute an LLM request for an agent with retries, fallback, and cost tracking."""
        route = self.get_route(agent)
        assert route.provider is not None

        effective_key = idempotency_key.strip() if isinstance(idempotency_key, str) else ""
        primary_request = request.model_copy(update={"model": request.model or route.model})
        reserved_cost = Decimal("0.000000")
        if session is not None and run_id is not None:
            if not effective_key:
                raise ValueError(
                    "Tracked ProviderRouter.invoke calls require a deterministic idempotency_key."
                )
            existing = get_completed_step(session, run_id, effective_key)
            if existing is not None:
                return self._response_from_step(existing, request.response_schema)
            input_chars = len(primary_request.user_prompt) + len(
                primary_request.system_prompt or ""
            )
            reserved_cost = estimate_max_request_cost_usd(
                route.provider,
                primary_request.model,
                input_chars=input_chars,
                max_output_tokens=primary_request.max_tokens,
                pricing=self._pricing,
            )
            reserve_budget_step(
                session,
                run_id=run_id,
                agent_name=agent,
                step_name=step_name or agent,
                idempotency_key=effective_key,
                estimated_cost_usd=reserved_cost,
                budget_usd=self._budget_usd,
                max_steps=self._max_steps,
                lock_row=lock_budget_check,
            )

        attempts = 0
        retry_events: list[dict[str, Any]] = []
        fallback_used = False
        lf_client = self._langfuse_client if run_id is not None else None
        with observe_llm_generation(
            lf_client,
            run_id=run_id or "",
            agent_name=agent,
            step_name=step_name or agent,
            model=primary_request.model,
            provider=route.provider,
        ) as lf_gen:
            try:
                response, attempts = self._execute_with_retries(
                    route.provider, primary_request, retry_events=retry_events
                )
            except ProviderError as exc:
                if (
                    exc.retryable
                    and self._enable_fallback
                    and route.fallback_provider is not None
                    and route.fallback_provider in self._providers
                ):
                    primary_attempts = 1 + self._max_retries
                    fallback_request = request.model_copy(update={"model": route.fallback_model})
                    try:
                        response, fb_attempts = self._execute_with_retries(
                            route.fallback_provider, fallback_request, retry_events=retry_events
                        )
                        attempts = primary_attempts + fb_attempts
                        fallback_used = True
                    except ProviderError as fb_exc:
                        total_attempts = primary_attempts + (
                            1 + (self._max_retries if fb_exc.retryable else 0)
                        )
                        self._update_lf_generation_error(
                            lf_gen,
                            fb_exc,
                            attempts=total_attempts,
                            provider=route.fallback_provider,
                            retry_events=retry_events,
                            fallback_attempted=True,
                            primary_error_type=type(exc).__name__,
                        )
                        failure_cost = (
                            reserved_cost
                            if isinstance(fb_exc, ProviderTimeoutError)
                            else Decimal("0")
                        )
                        self._record_failure(
                            session=session,
                            run_id=run_id,
                            agent=agent,
                            step_name=step_name,
                            idempotency_key=effective_key,
                            provider=route.fallback_provider,
                            model=route.fallback_model,
                            attempts=total_attempts,
                            error_message=str(fb_exc),
                            cost_usd=failure_cost,
                        )
                        raise
                else:
                    total_attempts = 1 + (self._max_retries if exc.retryable else 0)
                    self._update_lf_generation_error(
                        lf_gen,
                        exc,
                        attempts=total_attempts,
                        provider=route.provider,
                        retry_events=retry_events,
                        fallback_attempted=False,
                    )
                    failure_cost = (
                        reserved_cost if isinstance(exc, ProviderTimeoutError) else Decimal("0")
                    )
                    self._record_failure(
                        session=session,
                        run_id=run_id,
                        agent=agent,
                        step_name=step_name,
                        idempotency_key=effective_key,
                        provider=route.provider,
                        model=primary_request.model,
                        attempts=total_attempts,
                        error_message=str(exc),
                        cost_usd=failure_cost,
                    )
                    raise

            cost_usd, cost_status = resolve_step_cost(
                response.provider,
                response.model,
                response.usage,
                estimated_cost_usd=reserved_cost,
                pricing=self._pricing,
            )
            if lf_gen is not None:
                usage_details: dict[str, int] = {}
                if response.usage.input_tokens is not None:
                    usage_details["input"] = response.usage.input_tokens
                if response.usage.output_tokens is not None:
                    usage_details["output"] = response.usage.output_tokens
                if response.usage.total_tokens is not None:
                    usage_details["total"] = response.usage.total_tokens
                gen_meta: dict[str, Any] = {
                    "status": "completed",
                    "cost_status": cost_status,
                    "provider": response.provider,
                    "duration_ms": response.duration_ms,
                    "attempt_number": attempts,
                    "retry_count": max(0, attempts - 1),
                    "fallback_used": fallback_used,
                }
                if retry_events:
                    gen_meta["retry_events"] = retry_events
                lf_gen.update(
                    model=response.model,
                    usage_details=usage_details or None,
                    cost_details={"total": float(cost_usd)},
                    metadata=gen_meta,
                )

        if session is not None and run_id is not None and effective_key:
            output_payload: dict[str, object] = {
                "content": response.content,
                "cost_status": cost_status,
                "reserved_cost_usd": str(reserved_cost),
            }
            if response.structured_output is not None:
                output_payload["structured_output"] = response.structured_output.model_dump(
                    mode="json"
                )
            record_step_cost(
                session,
                run_id=run_id,
                agent_name=agent,
                step_name=step_name or agent,
                idempotency_key=effective_key,
                status="completed",
                provider=response.provider,
                model=response.model,
                usage=response.usage,
                cost_usd=cost_usd,
                duration_ms=response.duration_ms,
                attempt_number=attempts,
                output_data=output_payload,
            )
            if cost_usd > reserved_cost:
                post_total = get_run_total_cost(session, run_id)
                if post_total > self._budget_usd:
                    output_payload["budget_exceeded_after_call"] = True

        return response

    def _execute_with_retries(
        self,
        provider_name: ProviderName,
        request: LLMRequest,
        *,
        retry_events: list[dict[str, Any]] | None = None,
    ) -> tuple[LLMResponse, int]:
        """Call provider with exponential backoff + jitter on transient errors."""
        provider = self._providers.get(provider_name)
        if provider is None:
            raise ValueError(f"Provider '{provider_name}' is not registered.")

        attempts = 0
        while True:
            attempts += 1
            try:
                return provider.generate(request), attempts
            except BudgetExceededError:
                raise
            except ProviderError as exc:
                if not exc.retryable or attempts > self._max_retries:
                    raise
                delay = 0.0
                if self._retry_backoff_seconds > 0:
                    exp_delay = self._retry_backoff_seconds * (2 ** (attempts - 1))
                    delay = min(16.0, exp_delay * random.uniform(0.75, 1.25))
                    self._sleep_fn(delay)
                if retry_events is not None:
                    retry_events.append(
                        {
                            "provider": provider_name,
                            "attempt": attempts,
                            "error_type": type(exc).__name__,
                            "status_code": _extract_http_status(str(exc)),
                            "delay_seconds": round(delay, 2),
                        }
                    )

    @staticmethod
    def _update_lf_generation_error(
        lf_gen: Any,
        exc: Exception,
        *,
        attempts: int,
        provider: str,
        retry_events: list[dict[str, Any]] | None = None,
        fallback_attempted: bool = False,
        primary_error_type: str | None = None,
    ) -> None:
        if lf_gen is None:
            return
        status_code = _extract_http_status(str(exc))
        sanitized_summary = redact_string(str(exc))[:300]
        meta: dict[str, Any] = {
            "status": "failed",
            "error_type": type(exc).__name__,
            "retryable": getattr(exc, "retryable", False),
            "attempt_number": attempts,
            "provider": provider,
            "fallback_attempted": fallback_attempted,
            "error_summary": sanitized_summary,
        }
        if status_code is not None:
            meta["http_status"] = status_code
        if primary_error_type:
            meta["primary_error_type"] = primary_error_type
        if retry_events:
            meta["retry_events"] = retry_events
        status_msg = f"{type(exc).__name__} ({status_code})" if status_code else type(exc).__name__
        lf_gen.update(
            level="ERROR",
            status_message=status_msg,
            metadata=meta,
        )

    @staticmethod
    def _record_failure(
        *,
        session: Session | None,
        run_id: UUID | None,
        agent: str,
        step_name: str | None,
        idempotency_key: str | None,
        provider: str,
        model: str | None,
        attempts: int,
        error_message: str,
        cost_usd: Decimal = Decimal("0"),
    ) -> None:
        if session is None or run_id is None or not idempotency_key:
            return
        sanitized = redact_string(error_message)[:500]
        record_step_cost(
            session,
            run_id=run_id,
            agent_name=agent,
            step_name=step_name or agent,
            idempotency_key=idempotency_key,
            status="failed",
            provider=provider,
            model=model,
            cost_usd=cost_usd,
            attempt_number=max(1, attempts),
            error_message=sanitized,
        )

    @staticmethod
    def _response_from_step(
        step: RunStep,
        response_schema: type[BaseModel] | None,
    ) -> LLMResponse:
        output_data = step.output_data or {}
        content = str(output_data.get("content", ""))
        structured = None
        if response_schema is not None and "structured_output" in output_data:
            structured = response_schema.model_validate(output_data["structured_output"])
        provider_val: ProviderName = (
            "cloudflare" if step.model_provider == "cloudflare" else "gemini"
        )
        model_val = step.model_name or ""
        duration_ms = 0
        if step.started_at is not None and step.completed_at is not None:
            duration_ms = max(0, int((step.completed_at - step.started_at).total_seconds() * 1000))
        return LLMResponse(
            provider=provider_val,
            model=model_val,
            content=content,
            structured_output=structured,
            usage=TokenUsage(
                input_tokens=step.input_tokens,
                output_tokens=step.output_tokens,
            ),
            duration_ms=duration_ms,
        )
