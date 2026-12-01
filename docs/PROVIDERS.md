# AI Provider Integration Guide (Phase 3)

> Concise reference for `src/providers/` covering Google Gemini, Cloudflare Workers AI, central routing, and `run_steps` cost tracking.

## 1. Configuration

Provider credentials are loaded through `src/config.py` (`Settings`) from environment variables or `.env`:

```env
GOOGLE_API_KEY=
CLOUDFLARE_API_TOKEN=
CLOUDFLARE_ACCOUNT_ID=
```

No extra environment variables are required for model defaults or routing.

## 2. Architecture & Common Interface

`src/providers/` exposes a lightweight `LLMProvider` protocol (`base.py`) with two adapters:

- `GeminiProvider` (`gemini.py`): Uses `langchain-google-genai` (`ChatGoogleGenerativeAI`) for native LangChain `BaseChatModel` interoperability, Pydantic structured outputs (`.with_structured_output(..., include_raw=True)`), and `usage_metadata`.
- `CloudflareProvider` (`cloudflare.py`): Uses `httpx` directly against Cloudflare's OpenAI-compatible `/ai/v1/chat/completions` endpoint, with `response_format` (`json_schema`) and local Pydantic validation.

Callers and future agents must invoke `ProviderRouter.invoke(...)` rather than calling provider SDKs directly.

## 3. Initial Agent Assignments & Model Selection

Defined centrally in `src/providers/router.py` (`DEFAULT_AGENT_ROUTES`):

| Agent | Provider | Default Model | Notes |
|---|---|---|---|
| `supervisor` | None | None | Deterministic Python orchestration (no LLM) |
| `requirements_analyst` | `gemini` | `gemini-2.5-flash` | Extracts requirements into compliance matrix |
| `researcher` | `gemini` | `gemini-2.5-flash` | Evidence retrieval and synthesis |
| `estimator` | `gemini` | `gemini-2.5-flash` | Effort suggestions only; pricing remains deterministic Python |
| `writer` | `gemini` | `gemini-2.5-flash` | Drafts proposal sections |
| `compliance_reviewer` | `gemini` | `gemini-2.5-flash` | Verifies compliance coverage |

Pass a custom `routes` mapping to `ProviderRouter(...)` or `ProviderRouter.from_settings(settings, routes=...)` to change providers or models centrally without modifying agent code.

## 4. Invoking the Common Interface

```python
from src.config import get_settings
from src.providers import LLMRequest, ProviderRouter

router = ProviderRouter.from_settings(get_settings())
response = router.invoke(
    "requirements_analyst",
    LLMRequest(
        system_prompt="Extract mandatory tender requirements.",
        user_prompt=tender_excerpt,
        response_schema=MyPydanticSchema,
    ),
    run_id=run_id,
    step_name="extract_requirements",
    idempotency_key="extract-req-v1",
    session=session,
)
```

## 5. Structured Output Behaviour

- **Gemini**: Uses native schema enforcement via `ChatGoogleGenerativeAI.with_structured_output(schema, include_raw=True)`. Parsing failures raise `ProviderResponseError`.
- **Cloudflare**: Sends `response_format={"type": "json_schema", "json_schema": schema.model_json_schema()}` and validates the returned JSON string with `schema.model_validate_json(...)`. Invalid JSON or schema mismatches raise `ProviderResponseError`.

## 6. Cost Tracking & Budget Enforcement

- `cost_tracker.py` uses `Decimal` arithmetic (`Numeric(10, 6)`) and verified per-1M-token pricing in `DEFAULT_MODEL_PRICING` (`calculate_cost_usd`).
- Missing token counts or unknown `(provider, model)` pairs return `Decimal("0.000000")` rather than inventing counts or prices.
- `record_step_cost` persists usage, cost, duration, and status to `run_steps` and updates `runs.total_cost_usd`, deduplicating by `(run_id, idempotency_key)` to prevent duplicate cost records.
- `check_run_budget` enforces the **USD 3.00** per-tender cap (`BudgetExceededError`).

## 7. Failure, Retry & Fallback Behaviour

- **Transient errors** (`ProviderRateLimitError`, `ProviderTimeoutError`, `ProviderNetworkError`): Retried up to `max_retries` (default `2`) with linear backoff.
- **Permanent errors** (`ProviderAuthError`, `ProviderResponseError`, `BudgetExceededError`): Fail immediately without retries.
- **Fallback**: Disabled by default (`enable_fallback=False`). When explicitly enabled and `AgentRoute.fallback_provider` is set, fallback triggers **only** after retries are exhausted on a transient error—never on permanent errors or budget exhaustion—and preserves `response_schema` while recording the actual provider and model that succeeded.

## 8. Known Provider Limitations

- Cloudflare Workers AI structured-output adherence varies by model; smaller models may occasionally return invalid JSON, which is caught by local Pydantic validation (`ProviderResponseError`).
- `gemini-2.5-pro` input/output pricing increases above 200k prompt tokens; `DEFAULT_MODEL_PRICING` models the standard `<= 200k` tier and can be overridden per deployment.
