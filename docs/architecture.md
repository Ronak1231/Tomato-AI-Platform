# Architecture

Tomato AI Platform is a unified LLM gateway and enterprise control plane built with FastAPI, SQLAlchemy 2 (`asyncpg`), Alembic, PostgreSQL + `pgvector`, Redis, and a React + TypeScript + Vite console.

## Request Lifecycle (`POST /v1/chat/completions`)

1. **Middleware:** `RequestContextMiddleware` assigns/validates `X-Request-ID` and emits structured JSON logs (omitting headers, queries, and bodies); `BodyLimitMiddleware` caps payloads at `TAP_MAX_REQUEST_BODY_BYTES` (default 1 MiB).
2. **Authentication & Rate Limiting:** `authenticate` hashes `tap_<prefix>_<secret>` with `TAP_API_KEY_PEPPER` (HMAC-SHA256) and loads team policies (`rpm`, `budget_inr`, `token_budget`, `routing_policy`, `blocked_topics`, `guardrail_config`). `RedisRateLimiter` runs an atomic Lua sliding-window check per API key.
3. **Routing:** `routed_candidates` / `ProviderRegistry.resolve` resolves explicit model names or `"auto"` across registered providers (`openai`, `groq`, `anthropic`, `gemini`, `mistral`) respecting team defaults, team policy (`cheapest`/`fastest`/`best`), global defaults, global policy, and `X-Tomato-Chaos`.
4. **Guardrails (M5):** Enforces `blocked_topics`, runs heuristic prompt-injection checks, and redacts PII (email, phone, Aadhaar, PAN) *before* cache lookup or provider dispatch.
5. **Semantic Cache (M4):** Non-streaming, non-tool requests check Redis exact match and PostgreSQL `pgvector` cosine similarity (guarded by literal-identifier equality and team isolation). Cache hits record zero-INR trace entries.
6. **Budget Reservation & Resilient Execution (M3 + M2):** Reserves conservative INR/token headroom in PostgreSQL (`FOR UPDATE`), calls `ResilientExecutor` (attempt timeouts, request deadline, retries with jitter, `Retry-After`, per-process circuit breakers, fallback, client-disconnect cancellation), and settles usage attempts/requests with cancellation-shielded `best_effort` writes.
7. **Output Validation (M5):** Validates `json_object` / `json_schema` responses and performs up to one automatic repair retry on schema failure.

## Database Schema (Migrations `0001`–`0007`)

- `0001`: `vector` extension (`pgvector`).
- `0002`: `teams`, `api_keys`.
- `0003`: `teams.routing_policy` and mutual-exclusion check with defaults.
- `0004`: `usage_requests`, `usage_attempts`.
- `0005`: `teams.token_budget`, `teams.guardrail_config`, `budget_reservations`, `budget_events`.
- `0006`: `semantic_cache` (`vector(128)`), `guardrail_events`, trace columns on `usage_requests`.
- `0007`: `users`, `audit_logs`, `prompts`, `prompt_versions`, `eval_datasets`, `eval_runs`, `eval_results`, `provider_configs`, `refund_orders`.
