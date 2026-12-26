# Tomato AI Platform — Final Production Readiness & Technical Audit

**Audit Date:** 2026-12-26  
**Scope:** Read-only full-stack architecture, security, database, Redis/cache, provider/routing, refund agent, frontend, deployment, CI/testing, and performance/cost audit of `C:\Users\Admin\Documents\BackUp\Projects\tomato-ai-platform` (`HEAD`: `e02948d` on `main`).  
**Method:** Static inspection of source code, migrations `0001`–`0009`, deployment configurations, CI workflow, read-only local lint/typecheck/unit test execution (`scripts/check.ps1`, `npm run lint`, `npm test`), and non-intrusive live HTTP health/readiness probes. `.env` was never read, and no source code, schemas, live services, or Git state were modified.

---

## 1. Executive Summary

Tomato AI Platform is a feature-rich OpenAI-compatible LLM gateway, enterprise control plane, and refund-resolution reference agent built on FastAPI (Render Docker), React/TypeScript/Vite (Vercel), Neon PostgreSQL + `pgvector`, and TLS-enabled Redis (Upstash). Phase 1 and Phase 2 hardening closed several earlier critical flaws (atomic `auth_bootstrap`, `revoked_tokens` table, SQL `FOR UPDATE` budget reservations, cross-team evaluation read scoping, `execute_refund_tool` order-ID binding, and `pgvector` semantic-cache safeguards).

**Overall Readiness Verdict:**
- **Local Development:** **READY**
- **Internal Demonstration:** **READY** (with noted UI/role edge cases and free-tier cold starts)
- **Controlled Beta (trusted internal teams):** **NOT READY until P1 security, billing, and schema-drift fixes are applied**
- **Commercial / Multi-Tenant Production:** **NOT READY** (blocked by P1 authorization/revocation/rate-limit/budget bypasses, unbilled shadow calls, single-worker in-memory divergence, free-tier infrastructure limits, and incomplete frontend accessibility/error alignment)

---

## 2. System Architecture (Verified Against Implementation)

```text
  [Vercel SPA: frontend/]                 [SDK / Sample App / Scripts]
   React 18 + TS + Vite                     Authorization: Bearer tap_<prefix>_<secret>
   sessionStorage JWT + /sample-app         X-Tomato-Chaos: fail-provider=<name>
            |                                          |
            +--------------------+---------------------+
                                 | HTTPS + CORS
                                 v
  [Render Web Service: deploy/gateway.Dockerfile -> gateway.main:create_app]
   Middleware stack (outer -> inner):
     RequestContextMiddleware -> CORSMiddleware -> BodyLimitMiddleware -> UnhandledJsonMiddleware
     (Gated eval hooks: /api/eval/* mounted only when TAP_EVAL_HOOKS_ENABLED=true & prod allow flag)
            |
            +--> /api/auth/* & /admin/v1/* (control_auth, admin, prompts, tracing, experiments, refund_agent)
            +--> /mcp                      (JSON-RPC 2.0 spend analytics, JWT or tap_ key auth)
            +--> /v1/chat/completions, /v1/models, /v1/embeddings, /v1/usage
                    |
                    +--> Guardrails (guardrails.py: PII redaction incl. Hindi, blocked topics, injection flags, JSON repair)
                    +--> Rate Limiter (ratelimit.py: Redis Lua sliding-window RPM; degraded local fallback)
                    +--> Semantic Cache (cache.py: Redis exact + Neon pgvector cosine similarity)
                    +--> Routing & Budgets (providers.py, usage.py: cheapest/fastest/best, A/B on "auto", FOR UPDATE reservations)
                    +--> ResilientExecutor (execution.py, resilience.py: retries, deadlines, per-process circuit breakers, fallbacks)
                    |         |
                    |         +--> AsyncOpenAI SDK -> OpenAI | Groq | Anthropic | Gemini | Mistral
                    |
                    +--> Background Tasks:
                           - TraceProcessor (asyncio.Queue maxsize=2048, 5s flush on shutdown)
                           - ReservationReaper (every 30s reaps expired active budget_reservations)
                           - Shadow Traffic (unbounded asyncio.create_task -> candidate_provider.complete directly)
```

---

## 3. Implemented Functionality Summary

| Subsystem | Verification Status | Key Files |
|---|---|---|
| **OpenAI Gateway (`/v1/*`)** | Implemented & unit-tested; live Render health verified (`200`), live paid completions not invoked | [chat.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/chat.py), [providers.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/providers.py), [schemas.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/schemas.py) |
| **Routing, Retries, Circuit Breaker & Chaos** | Implemented & unit-tested (`X-Tomato-Chaos: fail-provider=<name>`, retries, jitter, per-process breaker) | [execution.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/execution.py), [resilience.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/resilience.py) |
| **Usage Ledger & Atomic Budgets (INR + Tokens)** | Implemented & unit-tested (`SELECT ... FOR UPDATE`, IST month bucketing, `ReservationReaper`) | [usage.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/usage.py) |
| **Redis Sliding-Window Rate Limiter** | Implemented & unit-tested (Lua ZSET sliding window + `degraded_local` fallback) | [ratelimit.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/ratelimit.py) |
| **Exact & Semantic Cache (pgvector)** | Implemented & unit-tested (semantic disabled by default; literal-ID & antonym guards) | [cache.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/cache.py) |
| **Guardrails & Hindi/Hinglish PII** | Implemented & unit-tested (email, phone, Aadhaar, PAN, Devanagari/Hinglish names/addresses, JSON repair) | [guardrails.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/guardrails.py) |
| **Control Plane Auth & RBAC** | Implemented & unit-tested (scrypt, HMAC-SHA256 JWT with `jti`, `auth_bootstrap`, `revoked_tokens`, `audit_logs`) | [control_auth.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/control_auth.py), [admin.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/admin.py) |
| **Prompt Registry & Evaluations** | Implemented & unit-tested (versioning, `{{var}}` rendering, publish/rollback, eval datasets & runs) | [prompts.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/prompts.py) |
| **Observability & Tracing** | Implemented & unit-tested (SQL percentile overview, attempt breakdown, async `TraceProcessor`) | [tracing.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/tracing.py) |
| **A/B Routing, Shadow Traffic & MCP Server** | Implemented & unit-tested; **has P1 schema/accounting/auth bugs** | [experiments.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/experiments.py), [mcp_server.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/mcp_server.py) |
| **Refund Reference Agent** | Implemented & unit-tested; gateway-only (`ASGITransport`), **global order table lacks team ownership** | [refund_agent.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/refund_agent.py) |
| **Frontend Console + `/sample-app`** | Implemented, typechecked (`tsc --noEmit`), and tested (7 Vitest tests) | [App.tsx](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/frontend/src/App.tsx), [SampleSitePage.tsx](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/frontend/src/pages/SampleSitePage.tsx) |

---

## 4. Security Findings Overview (See Remediation Plan for Full Matrix)

**Confirmed P1 (High) Security & Financial Integrity Findings (9):**
1. **`POST /mcp` ignores JWT revocation & Redis short-circuits DB revocation check:** `_authenticate_mcp` (`mcp_server.py:488-490`) awaits `_check_jti_revoked` without checking its return value, and `_check_jti_revoked` (`control_auth.py:410-418`) skips PostgreSQL `revoked_tokens` whenever Redis returns `None`.
2. **Revoked API key bypass in evaluations:** `run_evaluation` (`prompts.py:699-708`) selects from `api_keys` ordered by `is_active.desc()` without filtering `is_active.is_(True)`, letting teams whose keys were all revoked keep spending via evaluations.
3. **Unauthenticated `X-Forwarded-For` spoofing bypasses login lockout & bootstrap throttling:** `_client_ip` (`control_auth.py:468-473`) unconditionally trusts the leftmost `X-Forwarded-For` header.
4. **Team RPM bypass via unlimited key creation + unthrottled `/mcp`:** `enforce_rate_limit` (`ratelimit.py:211`) limits per `key:{key_id}` while `team_user` can create unlimited keys (`admin.py:424-454`). `/mcp` has no rate limit.
5. **PII leakage on eval & multi-turn tool-call paths:** `run_evaluation` (`prompts.py:796-865`) never calls `redact_messages`; `redact_messages` (`guardrails.py:144-154`) redacts `content` but skips `tool_calls[*].function.arguments`, `refusal`, and `name`.
6. **Global `refund_orders` lacks team ownership & customer authz:** Any `team_user` can read all customer emails/orders and refund/escalate any order ID (`refund_agent.py:32-46, 525-617`).
7. **Shadow LLM traffic bypasses budgets, ledger, and circuit breakers:** `execute_shadow_call` (`experiments.py:922-984`) calls `candidate_provider.complete` directly via unbounded `asyncio.create_task`, incurring unbilled, unbudgeted provider spend.
8. **Budget `block` policy bypassed & `/v1/embeddings` unconditionally blocked:** `chat.py:404-413` allows an unpriced primary model whenever a fallback is priced, while `create_embeddings` (`providers.py:333-341`) checks `"local"` pricing which `Settings.route_catalog` forbids.
9. **Schema drift (`0009` vs `ensure_tables`) & `promote_experiment` DB crash:** `experiments.py:31-118, 492-512` runs `create_all` missing constraints/indexes that `0009` then skips via `has_table()`, and `promote_experiment` (`experiments.py:661-686`) violates `ck_teams_policy_or_default`.

**Confirmed P2 (Medium) & P3 (Low) Findings:**
- `NaN` `Decimal` `InvalidOperation` 500 in `issue_refund` (`refund_agent.py:350-358`), unguarded `escalate_ticket` policy check (`refund_agent.py:388-396`), and `mcp_server.py` `params` / `sub` unhandled 500s (`lines 425, 444, 492`).
- Fallback completions cached under primary `model` key (`chat.py:644`); `TraceProcessor` drops `kind="telemetry"` events (`chat.py:568, 600` vs `tracing.py:76-88`); streaming A/B writes zero tokens/cost on chunk 1 (`chat.py:459-473`); schema repair retry is unreserved, marks `fallback_used=True`, and overwrites `"redacted"` trace action (`chat.py:487-542`, `usage.py:1029-1035`).
- Multi-worker state divergence (`PUT /admin/v1/providers/{p}`, `CircuitBreakers`, `MemoryRateLimiter` in degraded mode), `admin_jwt_secret` falling back to `api_key_pepper` (`control_auth.py:129-135`), SSRF metadata-IP gap for admin-configured `base_url` (`config.py:173-189`), and missing HTTP security/no-store headers.

---

## 5. Database & Neon Findings

- **Pooling & Transaction-Pool Compatibility (`backend/gateway/dependencies.py:18-35`, `config.py:263-272`):** Uses `asyncpg` with `pool_size=5`, `max_overflow=5`, `pool_recycle=120`, `pool_pre_ping=False`, `statement_cache_size=0` (required for Neon `-pooler`), `hide_parameters=True`, and enforced system-CA TLS (`use_postgres_tls=True`) for all non-local hosts.
- **Migration Guard (`backend/migrations/env.py:26-30`, `migration_guard.py:10-20`):** Blocks `--sql` mode and requires explicit shell `TAP_ALLOW_REMOTE_MIGRATION=<host>` before touching remote databases.
- **Migrations `0001`–`0009`:** Strictly linear with matching `downgrade()` functions, but:
  - Migration `0009` (`0009_shadow_and_ab_routing.py`) uses `inspector.has_table()` guards that conflict with `SqlExperimentStore.ensure_tables()` runtime `create_all()`, and `shadow_policies.team_id` (`unique=True`) permits duplicate `NULL` global policies in PostgreSQL.
  - Missing indexes: `budget_reservations(status, expires_at)` for `ReservationReaper` (`0005`), `vector_cosine_ops` HNSW/IVFFlat index on `semantic_cache.embedding` (`0006`), and no TTL cleanup job for expired `semantic_cache` rows or old telemetry tables.
  - `pool_pre_ping=False` (`dependencies.py:29`) risks transient 503s if Neon/PgBouncer closes idle connections before `120s`.

---

## 6. Redis & Caching Findings

- **TLS & Lifecycle:** Remote Redis enforces `ssl=True`, `ssl_cert_reqs="required"`, `ssl_check_hostname=True`, `socket_timeout=dependency_timeout_seconds`, and clean `aclose()` on shutdown (`dependencies.py:38-54`).
- **Rate Limiter (`backend/gateway/ratelimit.py`):**
  - `_SLIDING_WINDOW_LUA` (`lines 22-41`) is atomic and does not count rejected requests.
  - **Degraded Mode Nuance:** Although `Settings.rate_limit_fail_mode` defaults to `"open"`, `enforce_rate_limit` defaults `fail_policy="degraded_local"` (`line 194`), activating per-worker `MemoryRateLimiter` capped at `rate_limit_degraded_cap=20` rather than failing open—which still multiplies effective RPM across multiple workers and never evicts expired keys from `_windows`.
  - `is_blocked` (`lines 132-147`) uses 3 non-atomic Redis calls and ignores `fail_mode="closed"`.
- **Caching (`backend/gateway/cache.py`):** Cross-tenant isolation holds (SHA-256 `tap:cache:{team_id}:{hash}` and `WHERE team_id = :team_id`), dynamic requests (`user`, PII redacted, A/B, tools, streams, `no-store`) are excluded, and semantic matching is disabled by default (`cache_semantic_enabled=False`) with identifier and antonym guards (`_IDENTIFIER_RE`, `_intent_compatible`). Remaining bugs: caching fallback responses under primary model name (`chat.py:644`), Redis hits not incrementing `semantic_cache.hit_count` (`cache.py:242-247`), and possible orphaned Redis keys if PG `store()`/`invalidate_team()` fails asymmetrically.

---

## 7. LLM Providers & Routing Findings

- **Adapters (`backend/gateway/providers.py`):** Five providers (`openai`, `groq`, `anthropic`, `gemini`, `mistral`) wrap `AsyncOpenAI(..., max_retries=0)`. Only `GroqProvider` adapts `"developer"` → `"system"`. Non-OpenAI OpenAI-compatible endpoints (notably Gemini/Anthropic) receive `max_completion_tokens` and `stream_options={"include_usage": True}` uniformly without provider-specific stripping.
- **Circuit Breaker & Fallback (`backend/gateway/resilience.py`, `execution.py`):** Well-structured state machine (`CLOSED` → `OPEN` after 5 transport/5xx/invalid-response failures with `30s` recovery, or immediate `429` cooldown `5s–60s` → single-probe `HALF_OPEN`), equal-jitter backoff (`0.25s–2.0s`), max 2 attempts/provider / 4 total. Note: breaker state and runtime `PUT /admin/v1/providers/{p}` reloads are **per worker process**, and streaming settles the breaker probe on chunk 1 (`execution.py:199-200`).
- **Live Probe Observation (`2026-12-26`):** `https://tomato-ai-gateway-3eb4.onrender.com/health/live`, `/health/ready`, and `/api/auth/status` all returned HTTP `200` (`postgres: ok`, `redis: ok`, `needs_bootstrap: false`). `/api/eval/providers` returned `404` because competition eval hooks are disabled (`TAP_EVAL_HOOKS_ENABLED=false`, safe production default).

---

## 8. Frontend Findings

- **Routes & API Integration:** All 16 routes in [App.tsx](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/frontend/src/App.tsx) call real backend endpoints with loading, error, and empty states, responsive breakpoints (`1024px`, `640px`), and sticky desktop sidebar (`.sidebar`).
- **Role/Permission Mismatches (`team_user` UX bugs):**
  1. [PromptsPage.tsx](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/frontend/src/pages/PromptsPage.tsx): Auto-fetches `GET /admin/v1/prompts/{id}` for global prompts listed by `GET /admin/v1/prompts`, which returns `403` to `team_user` (`prompts.py:342`).
  2. [ExperimentsPage.tsx](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/frontend/src/pages/ExperimentsPage.tsx): Renders `Promote A/B` and `Stop` buttons on global experiments for `team_user`, which fail with `403`.
  3. [RefundAgentPage.tsx](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/frontend/src/pages/RefundAgentPage.tsx): Renders `Reset Seed Orders` (`admin`-only on backend) for `team_user`.
- **Security & Accessibility:** Control-plane JWT sits in JS-readable `sessionStorage` (`client.ts:3-26`) rather than `HttpOnly` cookies (requires strict XSS hygiene); several clickable `<tr>` rows and the trace drawer lack keyboard/ARIA dialog semantics; `TeamsPage` and `PromptsPage` edit controls lack `htmlFor`/`id` bindings; `GuardrailsPage` lacks pagination/filters beyond default `limit=50`.

---

## 9. Deployment, CI, Testing, Performance & Cost

- **Deployment Config Gaps:**
  - `render.yaml` (`plan: free`, `TAP_DEPENDENCY_TIMEOUT_SECONDS=10`) omits `WEB_CONCURRENCY`, `TAP_ADMIN_BOOTSTRAP_EMAIL`, and `TAP_ADMIN_BOOTSTRAP_PASSWORD`; `deploy/gateway.Dockerfile` uses `python:3.11-slim` without a pinned SHA256 digest.
  - Documentation drift: `docs/deployment.md` still references migrations `0001`–`0008` (omitting `0009`), `docs/architecture.md` & `docs/testing.md` mention `0001`–`0007`, and `docs/api-contract.md` omits `/admin/v1/experiments*`, `/admin/v1/shadow*`, and `/mcp`.
- **CI & Verified Test Counts:**
  - `.github/workflows/ci.yml` executes `unit` (`scripts/check.ps1`), `frontend` (`tsc --noEmit`, `vitest run`, `vite build`), and `integration` (`deploy/compose.test.yaml` + `pytest -m integration`).
  - **Executed during this read-only audit:**
    - `.\scripts\check.ps1`: `ruff check .` passed; `ruff format --check .` (`74 files already formatted`); `mypy` (`Success: no issues found in 31 source files`); `pytest -q` (**467 passed, 45 deselected** integration tests).
    - `frontend`: `npm run lint` (`tsc --noEmit`) passed; `npm test` (**7 passed** in `src/test/app.test.tsx`).
    - *Not re-run during read-only audit:* `45` PostgreSQL+Redis integration tests and `npm run build` (no files mutated).
- **Performance & Cost Caveats:**
  - [load_test_streams.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/scripts/load_test_streams.py) benchmarks FastAPI/SSE HTTP overhead against **in-memory fakes** (`_FastStore`, `_FastLedger`, `_InstantAllowLimiter`) and simulated upstream latency—it does **not** exercise Neon PostgreSQL `FOR UPDATE` locking, Redis Lua calls, or Render free-tier CPU/sleep limits (~50s cold starts, single worker by default).
  - Unindexed `budget_reservations`, `semantic_cache`, and Python-side `SqlExperimentStore.get_metrics` aggregation (`experiments.py:712`, N+1 in `list_experiments`) will degrade first under 10x sustained data growth.
  - Render free tier + Neon free tier sleep after idle periods and limit connection/memory budgets, making the current hosting stack suitable for demos/dev only—not commercial SLAs.

---

## 10. Five Most Important Next Actions

1. **Close auth, revocation & rate-limit P1s:** Enforce `_check_jti_revoked` return value in `_authenticate_mcp`, verify PostgreSQL `revoked_tokens` on Redis miss in `control_auth.py`, remove untrusted `X-Forwarded-For` parsing in `_client_ip`, key gateway RPM by `team_id`, cap keys per team, and rate-limit `POST /mcp`.
2. **Fix eval, PII & refund-agent P1s:** Filter `api_keys.c.is_active.is_(True)` in `run_evaluation`, apply `redact_messages` in `run_evaluation` and across `tool_calls[*].function.arguments`, scope `refund_orders` by `team_id` (and reject `NaN`/ineligible `escalate_ticket`), and fix `PromptsPage` / `ExperimentsPage` / `RefundAgentPage` UI-RBAC mismatches.
3. **Eliminate shadow billing bypass & unpriced budget loophole:** Route/meter shadow calls through `UsageLedger` + `CircuitBreakers` with bounded concurrency, require all candidates priced under `unpriced_model_policy="block"`, and allow `"local"` embedding pricing.
4. **Fix `0009` schema drift & `promote_experiment` crash:** Remove runtime `ensure_tables()` DDL (relying cleanly on Alembic `0001`–`0009`), fix `shadow_policies` global `NULL` uniqueness, clear `routing_policy=None` in `promote_experiment`, and add missing indexes (`budget_reservations`, `semantic_cache` pgvector HNSW, SQL A/B aggregation).
5. **Reconcile deployment docs & production worker topology:** Update `docs/deployment.md`, `docs/api-contract.md`, and `render.yaml` (documenting `0009`, `WEB_CONCURRENCY` vs Redis pub/sub reload + shared breaker/rate-limit semantics, and real DB/Redis load testing before beta).
