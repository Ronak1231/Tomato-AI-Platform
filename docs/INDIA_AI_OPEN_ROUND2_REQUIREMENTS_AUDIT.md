# India AI Open Round 2 — Complete Requirements Audit & Demonstration Readiness

**Project:** Tomato AI Platform (`C:\Users\Admin\Documents\BackUp\Projects\tomato-ai-platform`)  
**Audit Date:** 2026-12-23  
**Git Branch / Commit Inspected:** `deploy/production` (`fd56aa0`)  
**Audit Mode:** Read-only code, config, test execution, and isolated probe inspection (no application code or migrations were modified).

---

## 1. Executive Summary & Gemini Backup Answer

### Is Gemini Free API Connected as a Backup if Groq Goes Down?
**NO — not yet in runtime `.env` configuration.**
- **Code capability (PASS):** `backend/gateway/config.py` and `backend/gateway/providers.py` support `gemini` via its OpenAI-compatible endpoint (`https://generativelanguage.googleapis.com/v1beta/openai`) alongside `openai`, `groq`, `anthropic`, and `mistral`.
- **Actual runtime state (FAIL / NOT CONNECTED):** Inspecting `build_registry(get_settings())` without exposing secrets shows:
  - `registered_providers`: `['groq']` (`TAP_GROQ_API_KEY` set, `TAP_GROQ_MODELS="openai/gpt-oss-20b"`)
  - `gemini_enabled`: `True`, **`gemini_key_set`: `False`**, **`gemini_models`: `""`**
  - `default_provider`: `groq`, `default_model`: `openai/gpt-oss-20b`
  - `routing_policy`: `None`, `has_fallback_models`: `False`, `has_route_catalog`: `False`
- **Impact:** If Groq fails right now, there is **no second provider registered** and no `TAP_FALLBACK_MODELS` or `TAP_ROUTE_CATALOG` entry to fail over to Gemini. To activate Gemini as backup, `.env` (and Render secrets) must configure `TAP_GEMINI_API_KEY`, `TAP_GEMINI_MODELS`, and either `TAP_FALLBACK_MODELS` or `TAP_ROUTING_POLICY` + `TAP_ROUTE_CATALOG`.

### Overall Audit Summary
The repository has strong, well-tested foundations across Gateway API, Routing & Resilience, Budgets & Rate Limiting, and a real React/TypeScript Control Plane UI, **but this strict audit uncovered critical bugs and unverified gaps** that must be fixed before live competition demonstration or production sign-off:
1. **Live runtime only has 1 provider (`groq`); Gemini backup is not configured in `.env`.**
2. **Schema-repair `IntegrityError` on PostgreSQL (`chat.py` + `execution.py`):** On a JSON Schema repair retry, `ResilientExecutor._run` resets `total = 0`, assigning `attempt_number = 1` a second time (verified via `probe2.py`: `attempts: [(1, 'succeeded'), (1, 'succeeded')]`). On real PostgreSQL, `uq_usage_attempts_number` in migration `0004` will fail with `IntegrityError` -> `503 usage_store_unavailable`. Also `usage_requests.status` is prematurely marked `"succeeded"` after attempt 1 before repair runs.
3. **Cross-team authorization gaps in `prompts.py`:** `GET /admin/v1/evaluations/runs`, `GET /admin/v1/evaluations/runs/{run_id}`, and `POST /admin/v1/evaluations/runs` do not enforce `resolve_team_scope`; `POST /admin/v1/prompts/{prompt_id}/publish` allows a `team_user` to publish a global (`team_id=None`) prompt.
4. **Unpriced model budget edge case (`usage.py`):** When a team has `budget_inr` configured and calls an unpriced model (`max_candidate_cost_inr == 0`), `spent_inr + 0 + 0 > budget_inr` allows execution even when `spent_inr == budget_inr` (`>=` vs `>`), and unpriced models bypass INR limits unless `token_budget` is also set.
5. **Async trace queue unused on hot path (`tracing.py`, `chat.py`):** `TraceProcessor` is started in `main.py` lifespan, but `chat.py` never enqueues events to it; `RequestRecorder.finish()` awaits DB settlement synchronously (`best_effort` with `asyncio.wait`) before returning non-streaming responses.
6. **Integration & live deployment unverified:** All 39 PostgreSQL/Redis integration tests were deselected locally (no Docker/Postgres/Redis on host). Neon, Render, Vercel, and Upstash are not yet deployed/verified live.
7. **Bonus A (MCP Server) & Bonus B (A/B Routing) are NOT implemented.** Bonus C (Hindi PII) catches phone/email/Aadhaar/PAN in Hindi/Hinglish text, but does not detect Hindi personal names or Indian street addresses.

---

## 2. Overall Verdict

**Classification:** **2. PARTIALLY READY — Major features exist but important corrections are needed.**

---

## 3. Official 100-Point Evaluation Matrix

| Category | Max Points | Verified Points | Est. After Fixes | Status |
|---|---:|---:|---:|---|
| A. Gateway API | 15 | 13 | 15 | PARTIAL |
| B. Routing and Resilience | 15 | 12 | 15 | PARTIAL |
| C. Budgets and Limits | 10 | 8 | 10 | PARTIAL |
| D. Semantic Cache | 8 | 6 | 8 | PARTIAL |
| E. Guardrails | 12 | 7 | 12 | PARTIAL |
| F. Prompt Registry and Evals | 12 | 7 | 12 | PARTIAL |
| G. Observability | 10 | 7 | 10 | PARTIAL |
| H. Reference Agent | 8 | 6 | 8 | PARTIAL |
| I. Engineering | 10 | 6 | 10 | PARTIAL |
| **TOTAL** | **100** | **72** | **100** | **PARTIAL** |

*(Note: Verified points reflect only capabilities proven by inspected code + executed tests on this machine. No points are awarded for unrun integration tests or unconfigured live deployments.)*

---

## 4. Detailed Category Audit & Evidence

### A. Gateway API — 15 Points (Verified: 13/15 — PARTIAL)
- **OpenAI compatibility (`POST /v1/chat/completions`, `GET /v1/models`, `POST /v1/embeddings`):** **PASS.** Implemented in `backend/gateway/chat.py`, `backend/gateway/providers.py`, `backend/gateway/schemas.py`. Verified by `test_m1.py` and `test_guardrails_cache_providers.py`.
- **SSE streaming & termination:** **PASS.** `sse()` and `ProviderStreamResponse` in `chat.py` forward chunks, strip `x_groq`, request upstream `include_usage=True` while hiding extra usage chunks unless requested, and end with `data: [DONE]` on success or OpenAI error frame without `[DONE]` on mid-stream error (`test_streaming_frames_and_tool_call_deltas`, `test_streaming_include_usage`, `test_failure_mid_stream_sends_an_error_and_no_done`).
- **Tool/function calls:** **PASS.** Full round-trip of `tools`, `tool_choice`, `tool_calls`, `role="tool"`, `tool_call_id` verified in `test_tool_calls_round_trip_exactly` and `test_control_plane_and_agent.py`.
- **Auth, request IDs, error format:** **PASS.** `gateway/auth.py` (`tap_<prefix>_<secret>` HMAC-SHA256), `gateway/logging.py` (`X-Request-ID`), `gateway/errors.py` (OpenAI-compatible `error` object).
- **Provider errors/timeouts/malformed responses:** **PASS.** Handled in `gateway/resilience.py` and `gateway/providers.py` (`normalize_error`, `InvalidResponseError`).
- **Gap (-2 pts):** Live `/v1/chat/completions` against real Groq + Gemini backup was not run in this audit, and `GET /v1/models` currently returns only `openai/gpt-oss-20b` (1 provider) until Gemini is added to `.env`.

### B. Routing and Resilience — 15 Points (Verified: 12/15 — PARTIAL)
- **Global & per-team policies (`cheapest`, `fastest`, `best`):** **PASS.** `gateway/routing.py` (`rank_candidates`), `gateway/chat.py` (`routed_candidates`), migration `0003`. Verified in `test_routing.py`, `test_chat_routing.py`, `test_team_routing.py`.
- **Retries, jitter, `Retry-After`, deadlines, disconnect cancellation:** **PASS.** `gateway/resilience.py`, `gateway/execution.py`, `gateway/disconnect.py`. Verified in `test_resilience.py`, `test_execution.py`, `test_stream_resilience.py`, `test_disconnect.py`.
- **Circuit breaker (`closed`, `open`, `half_open`, recovery, cooldown):** **PASS.** `CircuitBreaker` in `gateway/resilience.py`: `failure_threshold=5`, `recovery_seconds=30.0`, single-probe `HALF_OPEN` gate, 429 cooldown (`default_cooldown=5.0`, `max_cooldown=60.0`).
- **Chaos header (`X-Tomato-Chaos: fail-provider=<name>`) & fallback:** **PASS in unit tests** (`test_chaos.py`, `test_e2e_flow.py`).
- **Gaps (-3 pts):**
  1. Gemini backup provider + `TAP_FALLBACK_MODELS` / `TAP_ROUTE_CATALOG` are **not configured** in `.env` right now, so live Groq outage fallback fails with 503.
  2. Circuit breaker state is per-process in memory (not shared across Render workers).
  3. `test_routing_store.py` (PostgreSQL policy constraint integration) was deselected locally.

### C. Budgets and Limits — 10 Points (Verified: 8/10 — PARTIAL)
- **Usage ledger & pricing snapshots:** **PASS.** `gateway/usage.py` (`usage_requests`, `usage_attempts`, `Price`, IST `budget_month`, decimal `ROUND_UP`, `Numeric(20, 10)`). Verified in `test_usage.py`.
- **Atomic reservations, expiry reaping, idempotent settlement, `GET /v1/usage`:** **PASS in unit tests** (`test_budgets_ratelimit.py`, `test_e2e_flow.py`).
- **Redis sliding-window RPM (`429` + `Retry-After`, open/closed fail mode):** **PASS in unit tests** (`gateway/ratelimit.py`, `test_budgets_ratelimit.py`).
- **Gaps (-2 pts):**
  1. **Unpriced model policy (`usage.py` lines 551–553):** `max_candidate_cost_inr` returns `Decimal(0)` for unpriced models, and `spent_inr + active_inr + reserved_inr > budget_inr` allows a request when `spent_inr == budget_inr` (`>` instead of `>=`), rather than enforcing a documented unpriced-model fallback cost or hard cap.
  2. Integration tests (`test_usage_store.py`, including PostgreSQL `FOR UPDATE` concurrency and Lua Redis execution) could not run locally without Docker/Postgres/Redis.

### D. Semantic Cache — 8 Points (Verified: 6/8 — PARTIAL)
- **Exact + semantic cache, team isolation, TTL, invalidation, bypass, zero-cost hit accounting:** **PASS in unit tests** (`gateway/cache.py`, `test_guardrails_cache_providers.py`).
- **False-positive opposite-pair probe (executed via `audit_probe.py`):**
  - `'Cancel my subscription.'` vs `'Renew my subscription.'`: cosine `0.7019` (< `0.92` -> `hit=False`)
  - `'Delete my account.'` vs `'Create a new account.'`: cosine `0.3941` (`hit=False`)
  - `'Refund my payment.'` vs `'Make another payment.'`: cosine `0.4769` (`hit=False`)
  - Order ID guard: `"order 101"` vs `"order 102"` blocked by `_literal_identifiers`.
- **Gaps (-2 pts):**
  1. `build_cache_key` omits `stop`, `seed`, and `user`; semantic lookup filters by `(team_id, model)` only (not isolating `response_format` or `system_prompt` hash explicitly).
  2. `compute_embedding` strips non-ASCII Devanagari tokens (`[a-z0-9_]+`), weakening semantic precision for non-English prompts; `HybridSemanticCache` PostgreSQL pgvector path has not been executed against a live Postgres+pgvector instance.

### E. Guardrails — 12 Points (Verified: 7/12 — PARTIAL)
- **PII redaction, blocked topics, heuristic prompt-injection controls, `guardrail_events`:** **PASS.** `gateway/guardrails.py`, `test_guardrails_cache_providers.py`.
- **JSON Schema validation & repair (`chat.py` lines 385–430):** **FAIL on real PostgreSQL / PARTIAL in memory.**
  - **Root cause:** `chat.py` calls `executor.complete(candidates, repair_params, request_id, recorder)` after attempt 1 already finished (`handle.succeeded()` marked `usage_requests.status = 'succeeded'`) and `ResilientExecutor._run` resets `total = 0`, producing **duplicate `attempt_number = 1`** (`probe2.py` output: `attempts: [(1, 'succeeded'), (1, 'succeeded')]`). On PostgreSQL, `uq_usage_attempts_number` in migration `0004` rejects the repair attempt with `IntegrityError` -> `503 usage_store_unavailable`.
  - Streaming schema repair is not supported (`response_format` validation runs on non-streaming `completion` only).
- **Hindi PII (`audit_probe.py`):** Phone/email/Aadhaar/PAN inside Hindi/Hinglish text are redacted; Hindi names (`राहुल शर्मा`) and Indian addresses (`12 MG Road Bengaluru`) are **not** detected.

### F. Prompt Registry and Evals — 12 Points (Verified: 7/12 — PARTIAL)
- **Prompt creation, versioning, `{{variable}}` extraction, publish/rollback, datasets, eval execution & comparison:** **PASS (code + unit helpers)** (`gateway/prompts.py`, `test_control_plane_and_agent.py`).
- **CRITICAL SECURITY FAILURES (-5 pts):**
  1. `GET /admin/v1/evaluations/runs` (`list_eval_runs`) returns runs across **all teams** without filtering by `user.team_id`.
  2. `GET /admin/v1/evaluations/runs/{run_id}` (`get_eval_run`) performs **no team ownership check**, allowing cross-team access to `output_text` and `expected_text`.
  3. `POST /admin/v1/evaluations/runs` (`run_evaluation`) does not verify `dataset.team_id` or `prompt.team_id` ownership.
  4. `POST /admin/v1/prompts/{prompt_id}/publish` skips `resolve_team_scope` when `prompt["team_id"] is None`, allowing any `team_user` to promote/rollback global prompts.
  5. Prompt edit metadata / delete and live HTTP endpoint tests against SQL store are missing.

### G. Observability — 10 Points (Verified: 7/10 — PARTIAL)
- **Request IDs, trace schema (`usage_requests` + `usage_attempts`), p50/p95 percentiles, dashboard overview & trace detail APIs, real frontend binding:** **PASS.** (`gateway/tracing.py`, `DashboardPage.tsx`, `TracingPage.tsx`).
- **Gaps (-3 pts):**
  1. `TraceProcessor` (`gateway/tracing.py`) is started in `main.py`, **but `chat.py` never calls `trace_processor.enqueue(...)`**. Instead `RequestRecorder.finish()` awaits the DB settlement synchronously (`best_effort`) before returning non-streaming answers.
  2. Circuit breaker transitions are exposed via `/admin/v1/providers` current state rather than persisted as historical events.
  3. Tracing SQL queries have not yet been integration-tested against PostgreSQL.

### H. Reference Agent — 8 Points (Verified: 6/8 — PARTIAL)
- **End-to-end tool-calling refund agent routing exclusively through `/v1/chat/completions`:** **PASS** (`gateway/refund_agent.py`, `RefundAgentPage.tsx`, `test_control_plane_and_agent.py`).
- **Server-side safety enforcement:** `execute_refund_tool` enforces INR 2000 auto-refund cap and 14-day delivery window regardless of LLM output.
- **Gaps (-2 pts):**
  1. `refund_agent.py` uses an inline system prompt rather than pulling the active template from the Prompt Registry.
  2. End-to-end execution against a live LLM provider (Groq/Gemini) and real PostgreSQL `refund_orders` has not yet been demonstrated.

### I. Engineering — 10 Points (Verified: 6/10 — PARTIAL)
- **Unit tests & static checks:** **PASS.** `.\scripts\check.ps1`: Ruff lint, Ruff format (65 files), mypy (29 files), pytest **443 passed**; Frontend `tsc --noEmit`, Vitest **2 passed**, `vite build` succeeded.
- **Docs, CI/CD, Dockerfile, Render/Vercel configs:** **PASS (prepared).** `.github/workflows/ci.yml`, `render.yaml`, `deploy/gateway.Dockerfile`, `frontend/vercel.json`.
- **Gaps (-4 pts):**
  1. **Integration tests (39 tests)** deselected locally (no Docker/Postgres/Redis).
  2. **Deployment status:** All 4 cloud targets (**Neon**, **Render**, **Vercel**, **Managed Redis**) are **Configuration prepared** only — none are deployed or verified live.
  3. **Controlled load test (`audit_probe.py`)** ran in-process with mocked provider (`422.5 req/s`, `p50=79.85ms`, `p95=92.60ms`, `p99=142.87ms`, `0` errors at 50 concurrency), showing `p95` exceeds 50 ms at 10x due to event-loop contention; no live DB/Redis load test has run yet.

---

## 5. Bonus Features Audit (+30 Pool)

| Bonus Feature | Status | Evidence & Gaps | Readiness |
|---|---|---|---|
| **Bonus A: MCP Server** | **NOT IMPLEMENTED** | No MCP server package, tools, or client test exists in the repository (cannot answer *"Which team spent the most yesterday?"* via MCP). | 0% |
| **Bonus B: A/B Routing with Online Metrics** | **NOT IMPLEMENTED** | Only static routing policies (`cheapest`/`fastest`/`best`) and offline `eval_runs` exist; no traffic splitting, experiment assignment, or online variant rollback. | 0% |
| **Bonus C: Hindi PII Detection** | **PARTIAL** | `redact_pii` catches phone, email, Aadhaar, and PAN inside Devanagari & Hinglish text (`audit_probe.py`), but **misses** Hindi personal names (`राहुल शर्मा`) and Indian street addresses (`12 MG Road Bengaluru`). | ~40% |

---

## 6. Security & Data Isolation Audit Summary

- **Strong controls verified:** HMAC-SHA256 API keys with pepper, scrypt password hashing, HS256 JWT expiry, `BodyLimitMiddleware`, remote HTTPS/TLS verification, `migration_guard.py`, `guardrails` PII redaction, and `semantic_cache` team isolation.
- **Confirmed vulnerabilities/gaps to fix:**
  1. **High:** Cross-team data leak & unauthorized access in `prompts.py` (`list_eval_runs`, `get_eval_run`, `run_evaluation`, and `publish_prompt_version` on global prompts).
  2. **Medium:** `refund_agent.py` endpoints (`/admin/v1/refund-agent/*`) allow any `team_user` to mutate/reset shared `refund_orders` without admin check or team isolation.
  3. **Low:** `TAP_CORS_ORIGINS` must be explicitly configured on Render in production.

---

## 7. Frontend Audit Summary

- All 12 pages (`DashboardPage`, `TeamsPage`, `ProvidersPage`, `UsagePage`, `BudgetsPage`, `CachePage`, `GuardrailsPage`, `PromptsPage`, `EvaluationsPage`, `TracingPage`, `RefundAgentPage`, `SettingsPage`, plus `LoginPage`) call real `/api/auth/*` and `/admin/v1/*` endpoints via `frontend/src/api/client.ts` with no hardcoded metrics.
- Loading, empty, error, pagination, and 401 session-expiry states are implemented and verified (`npm run lint`, `npm test` 2 passed, `npm run build`).
- **Remaining UI gap:** Add a client-side confirmation/toast feedback on team update and prompt-test execution; Vitest currently covers auth/dashboard/teams/401 flows (pages like Prompts, Evals, Traces, Refund Agent are compile-checked and build-verified, not individually unit-tested in Vitest yet).

---

## 8. Prioritized Correction Plan (Awaiting Approval)

1. **[P0 — Live Backup Provider]** Configure `TAP_GEMINI_API_KEY`, `TAP_GEMINI_MODELS`, `TAP_FALLBACK_MODELS`, and `TAP_ROUTE_CATALOG` in `.env` (and Render) so Groq -> Gemini failover works live.
2. **[P0 — Schema Repair Ledger Bug]** Fix `RequestRecorder` + `ResilientExecutor` (`chat.py`, `execution.py`, `usage.py`) so schema-repair retries allocate the next sequential `attempt_number` (never duplicate `1`) and only mark `usage_requests.status = 'succeeded'` after final validation passes.
3. **[P0 — Cross-Team Eval/Prompt Authorization]** Enforce `resolve_team_scope` on `list_eval_runs`, `get_eval_run`, `run_evaluation`, and require `admin` role to publish global (`team_id=None`) prompts; add cross-team security tests.
4. **[P1 — Unpriced Model Budget Guard & Cache Isolation]** Enforce `spent_inr >= budget_inr` when `budget_inr` is exhausted and document/apply a conservative default fallback rate for unpriced models; include `response_format` and `system_prompt` hash in semantic cache filtering.
5. **[P1 — True Async Trace Offloading & Load Optimization]** Enqueue non-critical trace persistence/rollups onto `TraceProcessor` instead of awaiting synchronously in the hot path, and verify `p95 < 50 ms` at 50 concurrent requests.
6. **[P1 — Deployment & Integration Verification]** Push `deploy/production` (let GitHub Actions run all 39 PostgreSQL+Redis integration tests), apply migrations `0001`–`0007` to Neon, deploy Render + Vercel + Redis, and run live E2E verification.
7. **[P2 — Bonus Features (if targeted)]** Add MCP Server (`gateway/mcp_server.py` answering *"Which team spent the most yesterday?"*), A/B traffic-splitting experiments, and Hindi/Hinglish NER/address PII patterns.

---

## 9. Post-Remediation Update (Phase 1 — 2026-12-23)

*(The sections above preserve the original pre-remediation audit of `72/100` verified points verbatim. This section records the post-remediation state verified after Phase 1 fixes; see [PHASE_1_REMEDIATION_REPORT.md](PHASE_1_REMEDIATION_REPORT.md) for full details.)*

### Fixes Verified in Phase 1
1. **Schema Repair & Ledger (`chat.py`, `execution.py`, `usage.py`, `fakes.py`):** Monotonic per-request `attempt_number` allocation prevents `uq_usage_attempts_number` collisions; request finalization deferred until post-repair validation completes; `MemoryLedger` enforces attempt-number uniqueness; unit + integration regression tests added.
2. **Eval & Prompt Authorization (`prompts.py`):** Enforced team-scope checks on `list_eval_runs`, `get_eval_run`, `run_evaluation`, `create_dataset`, and admin-only write/publish access on global (`team_id=None`) prompts.
3. **Admin Bootstrap (`control_auth.py`, `config.py`, `LoginPage.tsx`):** Interactive bootstrap disabled unless `TAP_ADMIN_BOOTSTRAP_TOKEN` is configured and verified in constant time under `_BOOTSTRAP_LOCK`.
4. **Semantic Cache Safety (`cache.py`, `config.py`, `chat.py`):** Semantic matching disabled by default (`TAP_CACHE_SEMANTIC_ENABLED=false`), added `request_hash` context isolation (system prompt, `response_format`, sampling params), `_intent_compatible()` negation/antonym guard, and dynamic/PII-redacted request bypass.
5. **Budget Enforcement (`usage.py`, `config.py`, `chat.py`):** Added `unpriced_model_policy` (`estimate` fallback rates or `block`), tightened exhausted budget boundary (`>=`), and forwarded `max_completion_tokens` to providers.
6. **Trace Processor (`tracing.py`, `main.py`, `chat.py`):** Wired `TraceProcessor(ledger=ledger)` for async cache-hit trace persistence and failure counting.
7. **Refund Agent & Key Rotation (`refund_agent.py`, `admin.py`):** Bound `allowed_order_id`, added `FOR UPDATE` locking, partial-refund caps, terminal-status guards, team-key ownership checks on `/resolve`, `require_admin` on `/reset`, and blocked rotation of revoked keys.

### Post-Remediation Test Results
- **Backend (`.\scripts\check.ps1`):** Ruff lint passed, Ruff format passed (66 files), mypy passed (29 source files), pytest **453 passed**, **40 integration tests deselected** (no Docker/Postgres/Redis on local host).
- **Frontend (`frontend/`):** `npm run lint` passed, `npm test` **2 passed**, `npm run build` succeeded.
- **Gemini Configuration Status:** Code-ready and documented in [deployment.md](deployment.md); `.env` currently has `providers: ['groq']`, `gemini_key_set: False`, `fallback_configured: False` awaiting user secret configuration.

### Updated Core Score Table (Post-Remediation)

| Category | Max Points | Original Verified | Post-Remediation Verified | Notes on Remaining Unverified Gap |
|---|---:|---:|---:|---|
| A. Gateway API | 15 | 13 | 13 | Needs live Groq + Gemini key verification |
| B. Routing and Resilience | 15 | 12 | 12 | Needs Gemini backup in `.env` + Postgres integration run |
| C. Budgets and Limits | 10 | 8 | 9 | Unpriced policy + boundary fixed; Postgres concurrency test deselected locally |
| D. Semantic Cache | 8 | 6 | 7 | Safe defaults, context isolation & opposite guards fixed; pgvector integration unrun locally |
| E. Guardrails | 12 | 7 | 11 | Schema repair attempt collision fixed & tested; Postgres integration test deselected locally |
| F. Prompt Registry and Evals | 12 | 7 | 10 | Cross-team eval/prompt RBAC fixed & tested; eval runs remain synchronous/unmetered |
| G. Observability | 10 | 7 | 8 | Async `TraceProcessor` wired for cache hits & telemetry; Postgres queries unrun locally |
| H. Reference Agent | 8 | 6 | 7 | Tool binding, caps, locking & endpoint auth fixed; live LLM run pending |
| I. Engineering | 10 | 6 | 7 | 453 unit + 2 frontend tests pass; 40 integration tests & cloud deploys still unrun |
| **TOTAL** | **100** | **72** | **84** | Remaining 16 pts require running the 40 integration tests + configuring Gemini + live deploy |

**Updated Verdict:** **2. PARTIALLY READY (Ready for Staging / CI Integration once Gemini key is configured and CI runs the 40 deselected integration tests).**

---

## 10. Post-Remediation Update (Phase 2 — Security Hardening & Live Integration Verification — 2026-12-23)

*(This section preserves Sections 1–9 intact and records Phase 2 hardening plus live PostgreSQL/pgvector/Redis integration verification; see [PHASE_2_SECURITY_AND_INTEGRATION_REPORT.md](PHASE_2_SECURITY_AND_INTEGRATION_REPORT.md) for full details.)*

### Fixes & Verification Completed in Phase 2
1. **Evaluation & Embedding Accounting (`prompts.py`, `providers.py`):** Added team-scoped rate limiting (`eval_team:{team_id}` / `eval_admin:{user.id}` for admin-only global datasets, and `embeddings` scope), budget reservation/settlement via `RequestRecorder`, `max_completion_tokens`, and failed-run `status="failed"` persistence.
2. **Redis Rate Limiter Failure Policies (`ratelimit.py`, `config.py`):** Replaced unrestricted global `fail_mode="open"` with endpoint-specific `FailurePolicy` (`"closed"`, `"degraded_local"` with per-process `MemoryRateLimiter` cap `TAP_RATE_LIMIT_DEGRADED_CAP`, and `"open"`).
3. **Auth Hardening & Atomic Multi-Worker Bootstrap (`control_auth.py`, `0008_phase2_auth_hardening.py`):** Added singleton `auth_bootstrap` (`id = 1`) atomic claim, JWT `jti` + `revoked_tokens` table + Redis revocation checks on logout, async scrypt password verification, and `(IP, email)` / per-IP failed-login throttling.
4. **Provider Override Persistence & Runtime Reload (`providers.py`, `admin.py`, `main.py`):** Wired `load_provider_overrides()` at startup and `apply_provider_overrides()` on `PUT /admin/v1/providers/{provider}` so persisted overrides immediately update `ProviderRegistry` and `/v1/models` without leaking secrets.
5. **Background Reservation Recovery (`usage.py`, `main.py`, `config.py`):** Added atomic `UPDATE ... RETURNING` claiming in `SqlUsageLedger.reap_expired_reservations()` plus periodic `ReservationReaper` background execution.
6. **Dashboard SQL Aggregation & Bounded Trace Durability (`tracing.py`):** Moved `GET /admin/v1/overview` percentile (`percentile_cont`) and aggregate counts into PostgreSQL with `LIMIT 15` recent rows, and bounded `TraceProcessor` (`maxsize=2048`, `dropped_count`, `failed_count`, 5s shutdown `flush()`).

### Phase 2 Verified Test Output
- **Backend (`.\scripts\check.ps1 -Integration` against disposable PostgreSQL 16 + pgvector + Redis):**
  - `ruff check .` passed; `ruff format --check .` passed (`69 files already formatted`); `mypy` passed (`29 source files`).
  - `pytest -q`: **461 passed, 44 deselected** (includes 8 new unit tests in `backend/tests/unit/test_phase2_hardening.py`).
  - `pytest -q -m integration`: **42 passed, 2 skipped, 461 deselected** (includes 4 new live stack tests in `backend/tests/integration/test_phase2_stack.py` plus fresh migration `0001`–`0008`). The 2 skips are `test_untrusted_certificate_is_rejected[postgres]` and `[redis]` (`TAP_POSTGRES_TLS=false`, `TAP_REDIS_TLS=false` on local test compose).
- **Frontend (`frontend/`):** `npm run lint` (`tsc --noEmit`) passed, `npm test` **2 passed**, `npm run build` succeeded.

### Updated Core Score Table (Post-Phase 2)

| Category | Max Points | Original Verified | Phase 1 Verified | Phase 2 Verified | Evidence & Remaining Unverified Gap |
|---|---:|---:|---:|---:|---|
| A. Gateway API | 15 | 13 | 13 | **14** | Chat, SSE streaming, tool calls, embeddings accounting & errors verified in unit + Postgres/Redis integration tests; `-1` pending live upstream Gemini/Groq run |
| B. Routing and Resilience | 15 | 12 | 12 | **13** | Circuit breaker, fallback & `PUT /admin/v1/providers/{provider}` DB persistence + runtime reload verified in live Postgres; `-2` pending real `TAP_GEMINI_API_KEY` failover test |
| C. Budgets and Limits | 10 | 8 | 9 | **10** | Eval & embeddings budgets, atomic `ReservationReaper`, Redis Lua rate limiter & endpoint failure policies verified against live Postgres + Redis |
| D. Semantic Cache | 8 | 6 | 7 | **8** | Safe default (`false`), `request_hash` context isolation, `_intent_compatible` negation/antonym guards & pgvector + Redis isolation verified live |
| E. Guardrails | 12 | 7 | 11 | **12** | Schema repair monotonic attempt numbering, deferred finalization & retry exhaustion verified under live Postgres `uq_usage_attempts_number` |
| F. Prompt Registry and Evals | 12 | 7 | 10 | **12** | Cross-team RBAC, eval rate limits/budgets (`RequestRecorder`) & failed-run status tracking verified in unit + Postgres integration suites |
| G. Observability | 10 | 7 | 8 | **10** | Async bounded `TraceProcessor` persistence + SQL `percentile_cont` overview aggregation verified against live PostgreSQL |
| H. Reference Agent | 8 | 6 | 7 | **7** | Tool binding, locking, caps & auth verified with mocked providers; `-1` pending live upstream LLM verification |
| I. Engineering | 10 | 6 | 7 | **8** | Migrations `0001`–`0008`, 461 unit + 42 integration tests + 2 frontend tests + atomic bootstrap + JWT revocation verified; `-2` pending TLS target tests, Neon/Render/Vercel deploy & 10x load test |
| **TOTAL** | **100** | **72** | **84** | **94** | Remaining 6 pts require live Gemini/Groq keys + TLS staging/production deployment & load verification |

**Updated Verdict (Post-Phase 2):** **4. DEMO READY (All core subsystems verified against real PostgreSQL/pgvector and Redis; awaiting live Gemini API key configuration and cloud deployment approval for Production Readiness).**
