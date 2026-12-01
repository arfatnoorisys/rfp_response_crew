# Phase 3 Research: AI Provider Integration (Gemini & Cloudflare Workers AI)

> Primary-source research notes for Phase 3 (`src/providers/`).

## 1. Google Gemini (`langchain-google-genai` + `google-genai`)

- **Primary Package**: `langchain-google-genai` (`ChatGoogleGenerativeAI`), backed by the official `google-genai` SDK.
- **Why LangChain for Gemini**:
  - Provides a standard `BaseChatModel` interface compatible with future LangGraph orchestration (Phase 11) and Langfuse callbacks (Phase 6).
  - Supports native Pydantic structured outputs via `.with_structured_output(schema, include_raw=True)`, returning both the parsed Pydantic model (`parsed`) and the raw `AIMessage` (`raw`) with standardized `usage_metadata` (`input_tokens`, `output_tokens`, `total_tokens`).
  - Supports explicit `timeout` and `max_retries` configuration.
- **Verified Pricing (Paid Tier, per 1M tokens)** ([ai.google.dev/gemini-api/docs/pricing](https://ai.google.dev/gemini-api/docs/pricing)):
  - `gemini-2.5-flash`: `$0.30` input / `$2.50` output (includes reasoning/thinking tokens).
  - `gemini-2.5-pro` (<= 200k prompt tokens): `$1.25` input / `$10.00` output (> 200k: `$2.50` input / `$15.00` output).

## 2. Cloudflare Workers AI (REST API via `httpx`)

- **Endpoint**: OpenAI-compatible Chat Completions endpoint at `https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1/chat/completions`.
- **Why Direct `httpx` for Cloudflare**:
  - `httpx` is already in the environment; a ~100-line client avoids adding `langchain-cloudflare` dependency/version coupling while giving explicit control over bearer auth, timeouts, HTTP status classification (401/403 vs 429 vs 5xx), `response_format` (`json_schema`), and `usage` parsing (`prompt_tokens`, `completion_tokens`, `total_tokens`).
- **Structured Output**:
  - Supported via `response_format={"type": "json_schema", "json_schema": <JSON schema>}` on supported instruction-tuned models, validated locally with Pydantic (`model_validate_json`).
- **Verified Pricing (USD equivalent per 1M tokens, $0.011 / 1,000 Neurons)** ([developers.cloudflare.com/workers-ai/platform/pricing](https://developers.cloudflare.com/workers-ai/platform/pricing)):
  - `@cf/meta/llama-3.3-70b-instruct-fp8-fast`: `$0.293` input / `$2.253` output.
  - `@cf/meta/llama-3.1-8b-instruct-fp8-fast`: `$0.045` input / `$0.384` output.

## 3. Provider Differences & Normalization

- **Gemini** supports native schema enforcement via `google-genai` and reports token usage via LangChain `usage_metadata`.
- **Cloudflare Workers AI** supports `response_format: json_schema` on compatible models via `/ai/v1/chat/completions`, though smaller or unsupported models may return invalid JSON or ignore schema constraints; local Pydantic validation catches and surfaces these as structured-output errors.
- **Cost & Budget**: Both providers normalize token usage to `input_tokens`, `output_tokens`, `total_tokens` (or `None` when omitted), and costs are computed using `Decimal` against the USD 3.00 per-run budget in `run_steps` / `runs.total_cost_usd`.
