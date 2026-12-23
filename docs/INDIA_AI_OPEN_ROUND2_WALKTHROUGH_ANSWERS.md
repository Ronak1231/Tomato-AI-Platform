# India AI Open Round 2 — Live Walkthrough Technical Answers

All answers below describe the **actual verified implementation** in `backend/gateway/` as of commit `fd56aa0`.

---

## 1. Where does the hot path end?

Tracing `POST /v1/chat/completions` (`backend/gateway/chat.py`):

1. **Ingress Middleware (Synchronous, in-process):**
   - `RequestContextMiddleware` (`gateway/logging.py`) assigns/validates `X-Request-ID` and starts a timer.
   - `BodyLimitMiddleware` (`gateway/limits.py`) reads and bounds the body up to `TAP_MAX_REQUEST_BODY_BYTES` (1 MiB default).
2. **Auth & Rate Limit (Synchronous I/O):**
   - `authenticate()` (`gateway/auth.py`) HMAC-hashes the Bearer key and runs `SqlTeamStore.find_key()` (PostgreSQL `SELECT`), plus `touch_key()` (best-effort `UPDATE`, throttled to once/minute/key).
   - `enforce_rate_limit()` (`gateway/ratelimit.py`) runs an atomic Redis Lua sorted-set sliding window (`redis.eval`).
3. **Routing, Guardrails & Cache Lookup (Synchronous):**
   - `routed_candidates()` / `ProviderRegistry.resolve()` ranks eligible models.
   - `guardrails.py` checks `blocked_topics`, heuristic prompt-injection patterns (writing `guardrail_events` to Postgres if triggered), and redacts PII before cache or provider calls.
   - `HybridSemanticCache.lookup()` (`gateway/cache.py`) checks Redis exact match (`GET`), then PostgreSQL `semantic_cache` exact match & `pgvector` cosine distance (`<=>`) if `temperature <= 0.3`. **On a cache hit**, `hit_recorder.start()` + `hit_recorder.finish()` write the zero-cost trace and the HTTP response returns immediately without calling an LLM provider.
4. **Budget Reservation & Provider Execution (Synchronous):**
   - `RequestRecorder.start()` (`INSERT` into `usage_requests`) and `reserve_budget()` (`SELECT ... FOR UPDATE` on `teams`, expired-reservation reaping, `INSERT` into `budget_reservations`).
   - `ResilientExecutor` (`gateway/execution.py`) executes `begin()` (`reserve_attempt` + `mark_dispatched` in Postgres), calls the upstream provider (`AsyncOpenAI`) inside `run_until_disconnect` (watching for client disconnect), and handles retries/fallbacks.
5. **Where the hot path actually ends today (Audit Finding):**
   - **Streaming (`stream=True`):** The HTTP response starts streaming immediately once the first chunk arrives (`ProviderStreamResponse`); attempt/request settlement (`_settle_record` -> `finish_attempt`, `finish_request`, `settle_budget`) runs in `finally` when the stream closes.
   - **Non-streaming (`stream=False`):** `ResilientExecutor.complete()` awaits `handle.succeeded()` -> `RequestRecorder.finish()` -> `best_effort()` which creates a shielded background `asyncio.Task` **and awaits `asyncio.wait({write}, timeout=dependency_timeout + 1s)`** before returning the `JSONResponse`. Likewise `cache.store()` runs before returning.
   - **Note:** `TraceProcessor` (`gateway/tracing.py`) is started in `main.py` lifespan, but is **not yet wired into `chat.py`**. Moving non-critical trace/cache writes onto `TraceProcessor` will shorten the synchronous hot path so it ends immediately after receiving/validating the provider response.

---

## 2. How does the circuit breaker open and close?

Implemented in `CircuitBreaker` and `CircuitBreakers` (`backend/gateway/resilience.py`):

- **Scope & Concurrency:** One `CircuitBreaker` instance per provider name inside `ResilientExecutor.breakers` (in-memory per worker process; atomic within the asyncio event loop since no transition method awaits). Every state transition increments `_generation` so stale in-flight results from an older generation are ignored.
- **Configuration (`BreakerConfig` defaults):**
  - `failure_threshold = 5` consecutive unhealthy failures
  - `recovery_seconds = 30.0` open cooldown
  - `default_cooldown = 5.0` (429 without `Retry-After`), `max_cooldown = 60.0`
- **States & Transitions:**
  1. **`CLOSED` (Normal):** `acquire()` issues a `Permit(generation, probe=False)` unless `_clock() < _cooldown_until`. Any success resets `_failures = 0`. Unhealthy failures (`TIMEOUT`, `CONNECTION`, `SERVER_ERROR`, `INVALID_RESPONSE`) increment `_failures`. Client errors (`4xx`) and `429` do **not** increment `_failures` (429 instead sets `_cooldown_until` for `min(retry_after or 5s, 60s)`). When `_failures >= 5`, state moves to `OPEN` and records `_opened_at`.
  2. **`OPEN` (Failing Fast):** `acquire()` returns `None`; `ResilientExecutor._run` logs `provider_skipped` and advances immediately to the next fallback candidate.
  3. **`HALF_OPEN` (Probing Recovery):** Once `_clock() - _opened_at >= 30.0`, reading `.state` moves `OPEN -> HALF_OPEN`. `acquire()` sets `_probing = True` and grants **exactly one** probe permit (`probe=True`); concurrent requests get `None` and skip to fallback.
     - If the probe succeeds (or for a stream, delivers its first chunk), `_move_to(CLOSED)` resets `_failures = 0`.
     - If the probe fails with an unhealthy error, `_move_to(OPEN)` restarts the 30s cooldown.
     - If the probe is cancelled (`permit.release()`), `_probing` resets to `False` so another request can probe.
- **When Secondary Provider Also Fails:** `ResilientExecutor._run` exhausts all candidates within `request_deadline_seconds` (90s) and `RetryPolicy` (`max_attempts_per_provider=2`, `max_total_attempts=4`), then returns normalized HTTP `502`/`503`/`504` (`provider_error`, `provider_rate_limited`, `provider_timeout`, or `provider_unavailable` if all breakers were open).

---

## 3. How do you stop the cache from serving a wrong answer?

Implemented in `backend/gateway/cache.py` and `backend/gateway/chat.py`:

1. **Pre-Cache PII Redaction:** Guardrails redact emails, phones, Aadhaar, and PAN *before* `build_cache_key()` or `cache.store()`, preventing raw PII from entering Redis or `semantic_cache`.
2. **Strict Team & Model Isolation:**
   - Exact cache key (`SHA-256`) hashes `team_id`, `model`, redacted `messages` (including `system`/`developer` roles), `temperature`, `top_p`, `max_completion_tokens`, and `response_format`.
   - Redis keys are namespaced `tap:cache:{team_id}:{cache_key}`, and PostgreSQL queries filter `WHERE team_id = :team_id AND model = :model AND expires_at > :now`.
3. **High Similarity Threshold + Temperature Gate:** Semantic lookup only runs when `temperature is None or temperature <= 0.3` and requires cosine similarity `>= 0.92` (`TAP_CACHE_SIMILARITY_THRESHOLD`). Verified on opposite pairs (`audit_probe.py`):
   - `"Cancel my subscription."` vs `"Renew my subscription."` -> cosine `0.7019` (no hit)
   - `"Delete my account."` vs `"Create a new account."` -> cosine `0.3941` (no hit)
   - `"Refund my payment."` vs `"Make another payment."` -> cosine `0.4769` (no hit)
4. **Literal Identifier Guard (`_literal_identifiers`):** Semantic hits require exact equality of extracted numbers and order/ticket IDs (`\b(?:[A-Z]{2,}-\d+|\d+(?:\.\d+)?)\b`) between the incoming prompt and cached `prompt_text`, preventing `"Check order 101"` from returning `"Check order 102"`'s answer (`test_guardrails_cache_providers.py`).
5. **Dynamic / Tool / Stream Exclusions & Bypass:** Requests with `stream=True`, tool calls (`uses_tools`), `X-Tomato-Chaos`, or `Cache-Control: no-cache` / `no-store` / `X-Tomato-Cache: bypass` never read from or write to cache. Operators can purge a team's cache anytime via `POST /admin/v1/cache/invalidate`.

---

## 4. What breaks first at 10x traffic?

### Isolated In-Process Load Test Results (`audit_probe.py`, mocked provider, no DB/Redis I/O)
- **1x** (`c=5, n=25`): `124.9 req/s`, `p50=8.38 ms`, `p95=98.95 ms`, `p99=100.53 ms`, `errors=0`
- **2x** (`c=10, n=50`): `486.7 req/s`, `p50=15.99 ms`, `p95=17.90 ms`, `p99=18.20 ms`, `errors=0`
- **5x** (`c=25, n=100`): `476.1 req/s`, `p50=39.66 ms`, `p95=43.97 ms`, `p99=44.90 ms`, `errors=0`
- **10x** (`c=50, n=200`): `422.5 req/s`, `p50=79.85 ms`, `p95=92.60 ms`, `p99=142.87 ms`, `errors=0`

### First Observed & Architectural Bottlenecks
1. **Single-Process Event-Loop Overhead at 10x (Observed):** Even without remote DB/Redis I/O, gateway overhead crosses the 50 ms `p95` target between 5x (`43.97 ms`) and 10x (`92.60 ms`) due to ASGI body buffering/replay (`BodyLimitMiddleware`), per-request `structlog` JSON serialization, and synchronous `best_effort` settlement awaits.
2. **PostgreSQL Row-Lock Contention & Sequential Round-Trips (Architectural — First to Break in Production):** With Neon PostgreSQL in production, a single team at 10x concurrency hits `SELECT ... FROM teams WHERE id = :team_id FOR UPDATE` inside `reserve_budget()` (`gateway/usage.py`), serializing every concurrent request for that team across multiple sequential Postgres transactions (`find_key`, `create_request`, `reserve_budget`, `reserve_attempt`, `mark_dispatched`, `finish_attempt`, `finish_request`, `settle_budget`) inside SQLAlchemy's default `QueuePool` (5 connections + 10 overflow).
3. **Recommended Improvements:**
   - Combine `create_request` + `reserve_budget` + `reserve_attempt` or move non-blocking `finish_request` / trace logging onto `TraceProcessor`.
   - Use Redis-backed atomic budget counters synced periodically to Postgres (or short-lived advisory/atomic `UPDATE` without holding `FOR UPDATE` across aggregation queries) and tune `pool_size` / `max_overflow` for Render + Neon `-pooler`.
