# Architecture — Tomato AI Platform

Tomato AI Platform is an enterprise OpenAI-compatible LLM gateway and AI control plane built to centralize governance, cost control, resilience, caching, guardrails, prompt versioning, evaluation, observability, and agent tool execution across product teams.

---

## 1. System Architecture Diagram

```text
+------------------------------------------------------------------------------+
|  Clients & Control Plane                                                     |
|  - Product Teams / OpenAI SDK / cURL -> /v1/chat/completions, /v1/models,   |
|    /v1/embeddings, /v1/usage                                                 |
|  - Competition Eval Hooks (gated)     -> POST /api/eval/team, GET /api/eval/providers |
|  - MCP Clients / Inspector            -> POST /mcp (JSON-RPC 2.0) & stdio   |
|  - React + TS Console (Vercel SPA)    -> /api/auth/*, /admin/v1/*, /sample-app |
+------------------------------------+-----------------------------------------+
                                     | HTTPS + TLS + CORS
                                     v
+------------------------------------------------------------------------------+
|  FastAPI Gateway & Control Plane (Render Docker · gateway/main.py)          |
|                                                                              |
|  Middleware (Outer -> Inner):                                                |
|   RequestContextMiddleware -> CORSMiddleware -> BodyLimitMiddleware -> UnhandledJsonMiddleware |
|                                                                              |
|  Hot Path (POST /v1/chat/completions):                                       |
|   1. Auth (auth.py): HMAC-SHA256 tap_<prefix>_<secret> + team policy load    |
|   2. Rate Limit (ratelimit.py): Redis Lua sliding-window RPM (team-scoped)   |
|   3. Guardrails In (guardrails.py): blocked_topics, prompt-injection, PII    |
|      redaction (email, phone, Aadhaar, PAN, Hindi/Hinglish names/addresses)  |
|   4. Semantic Cache (cache.py): Redis exact hash -> Neon pgvector cosine     |
|      lookup (team_id + model + context_hash + identifier/antonym guards)     |
|   5. Routing & Budget Reserve (providers.py, usage.py): team/global policy   |
|      (cheapest/fastest/best), A/B traffic split on "auto", X-Tomato-Chaos,   |
|      atomic PostgreSQL FOR UPDATE monthly INR & token reservation            |
|   6. ResilientExecutor (execution.py, resilience.py): retries + equal-jitter |
|      backoff, Retry-After, per-process circuit breakers, fallback chain      |
|   7. Output Guardrail (chat.py): json_object/json_schema validation + 1      |
|      automatic repair retry (non-streaming)                                  |
|   8. Synchronous Ledger Settlement + Async Trace/Shadow Offload:             |
|      RequestRecorder settles attempts/budget -> TraceProcessor (Queue 2048)  |
|      + ReservationReaper (30s) + optional Shadow Traffic background task     |
+--------------------+----------------------------------+----------------------+
                     |                                  |
                     v                                  v
+------------------------------------+  +--------------------------------------+
| Neon PostgreSQL + pgvector         |  | Upstash TLS Redis                    |
| - Pooled (-pooler, stmt_cache=0)   |  | - Atomic Lua sliding-window RPM      |
| - Direct host for Alembic (0001-10)|  | - Exact response cache (TTL)         |
| - Control plane, ledger, traces,   |  | - JWT jti revocation cache           |
|   pgvector cache, prompts, evals,  |  |                                      |
|   A/B, shadow, refund_orders       |  +--------------------------------------+
+------------------------------------+
                     |
                     v Upstream HTTPS (AsyncOpenAI SDK)
      OpenAI | Groq | Anthropic | Google Gemini | Mistral
```

---

## 2. Data Model (Migrations `0001`–`0010`)

| Migration | Tables / Objects | Purpose & Key Constraints |
|---|---|---|
| `0001` | `vector` extension | Enables `pgvector` for `vector(128)` cosine similarity search. |
| `0002` | `teams`, `api_keys` | Team configuration (`slug`, `rpm`, `budget_inr`, `default_provider`, `default_model`, `blocked_topics`) and HMAC-SHA256 `key_hash` + `key_prefix`. |
| `0003` | `teams.routing_policy` | Adds `cheapest` / `fastest` / `best` routing policy with `ck_teams_policy_or_default` mutual exclusion check. |
| `0004` | `usage_requests`, `usage_attempts` | Logical request ledger and per-attempt provider/model/token/INR pricing snapshots (`NUMERIC`), unique `(request_id, attempt_number)`. |
| `0005` | `teams.token_budget`, `teams.guardrail_config`, `budget_reservations`, `budget_events` | Atomic monthly IST budget reservations, expiry reaping, and reserve/settle/release audit trail. |
| `0006` | `semantic_cache`, `guardrail_events`, `usage_requests` trace columns | `vector(128)` team-scoped cache (`team_id, model, request_hash`), guardrail audit events, and latency/cache/fallback/prompt trace fields. |
| `0007` | `users`, `audit_logs`, `prompts`, `prompt_versions`, `eval_datasets`, `eval_runs`, `eval_results`, `provider_configs`, `refund_orders` | Control-plane RBAC (`admin` / `team_user`), immutable admin audit log, prompt versioning/publishing, evaluation datasets/runs/results, provider overrides, and M8 mock orders DB. |
| `0008` | `auth_bootstrap`, `revoked_tokens` | Singleton `auth_bootstrap` (`id=1`) for atomic first-admin initialization and `jti` revocation persistence. |
| `0009` | `ab_experiments`, `ab_observations`, `shadow_policies`, `shadow_results` | Live A/B routing traffic splits, latency/cost observations, and non-blocking shadow comparison policies/results. |
| `0010` | `refund_orders.team_id`, `refund_orders.refunded_amount_inr` | Team ownership scoping (`ix_refund_orders_team_id`) and cumulative partial-refund tracking on `refund_orders`. |

---

## 3. Walkthrough Design Notes & Trade-Offs

### Where Does the Hot Path End?
- **Synchronous hot path (`POST /v1/chat/completions`):** Request validation → team API-key auth → Redis Lua RPM check → input guardrails & PII redaction → exact/semantic cache lookup → PostgreSQL `FOR UPDATE` budget reservation → `ResilientExecutor` upstream provider call (or fallback) → JSON schema validation (+ optional 1 repair retry) → `usage_attempts` / `usage_requests` budget settlement → HTTP response returned to caller.
- **Asynchronous post-hot-path work:** Cache-hit telemetry persistence (`TraceProcessor` bounded `asyncio.Queue(maxsize=2048)`, drained on shutdown with 5s timeout), optional candidate model comparison (`Shadow Traffic`), and periodic `ReservationReaper` (every 30s).

### How Does the Circuit Breaker Open and Close?
- **Closed → Open:** After `5` consecutive transport/timeout/5xx/`InvalidResponse` failures (`failure_threshold=5`) or immediately on upstream `429 RateLimitError` (with `Retry-After` clamped to `5s–60s`). Requests skip open providers immediately and fail over to the next candidate without retry storms.
- **Open → Half-Open:** After `recovery_seconds=30.0` (or `429` cooldown expiry), exactly one probe request (`HALF_OPEN`) is permitted using an atomic generation counter.
- **Half-Open → Closed / Re-Open:** If the single probe succeeds, failure counters reset (`CLOSED`); if it fails or rejects, the breaker returns to `OPEN` for another cooldown window.
- **Trade-off:** Breakers live in-process per worker so hot-path checks add zero network latency, trading cluster-wide breaker synchronization in multi-worker setups.

### How Do We Stop the Semantic Cache from Serving a Wrong Answer?
1. **Strict tenant & prompt isolation:** Every Redis key and `pgvector` SQL query filters by `team_id`, resolved `model`, and `context_hash` (system/developer messages + `temperature`, `top_p`, `max_completion_tokens`, `response_format`).
2. **Dynamic & safety exclusions:** Requests with `stream=true`, tools, `user` identifier, PII redaction, A/B experiments, or `Cache-Control: no-cache` / `no-store` bypass semantic lookup/writes.
3. **Literal-identifier lock (`_IDENTIFIER_RE`):** Prompts must match on embedded numbers/order IDs (`ORD-101` ≠ `ORD-102`).
4. **Antonym / intent compatibility check (`_intent_compatible`):** Negation shifts and mutually exclusive intent pairs (e.g., `cancel` vs `renew`, `delete` vs `create`, `refund` vs `another payment`) reject semantic hits even at high cosine similarity (`>= 0.92`).
5. **Safe default:** `TAP_CACHE_SEMANTIC_ENABLED` defaults to `false` (exact match on SHA-256 prompt hash on by default; semantic matching enabled explicitly per deployment/team).

### What Breaks First at 10x Traffic?
1. **Free-tier compute & database connections first:** Single-worker Render free container (`512 MB` RAM, cold-start sleep) and `pool_size=5, max_overflow=5` (`10` max connections/worker) plus `SELECT ... FOR UPDATE` serialization per high-traffic team in PostgreSQL `reserve_budget()`.
2. **Upstream provider RPM/TPM limits:** Provider `429` responses trip circuit breakers onto backups (`Gemini`/`OpenAI`).
3. **In-memory `TraceProcessor` queue & `semantic_cache` sequential scan:** High cache-hit bursts saturate the `2048`-item queue, and growing `semantic_cache` rows without an HNSW index slow cosine vector ordering (`pgvector`).
4. **Mitigation path:** Scale `WEB_CONCURRENCY`, move `pool_size` / Neon compute tier up, add `pgvector` HNSW index + `(status, expires_at)` index on `budget_reservations`, and move trace ingestion + rate-limit state to dedicated worker queues/Redis clusters.
