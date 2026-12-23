# Phase 2 Security Hardening and Integration Verification Report — Tomato AI Platform

**Date:** 2026-12-23  
**Scope:** Phase 2 remediation and full PostgreSQL (`pgvector`) + Redis integration verification following [PHASE_1_REMEDIATION_REPORT.md](PHASE_1_REMEDIATION_REPORT.md), [INDIA_AI_OPEN_ROUND2_REQUIREMENTS_AUDIT.md](INDIA_AI_OPEN_ROUND2_REQUIREMENTS_AUDIT.md), and [FINAL_SECURITY_REVIEW.md](FINAL_SECURITY_REVIEW.md).  
**Rules Observed:** No `.env` read or exposed; no secrets committed; no `git add`/`commit`/`push`; no backups removed; no production migrations run; no cloud deployments created; no MCP or A/B routing bonuses implemented.

---

## 1. Phase 2 Findings, Root Causes, and Remediations

### 1.1 Evaluation & Embedding Accounting (`POST /admin/v1/evaluations/runs`, `POST /v1/embeddings`)
- **Finding:** Evaluation runs and embeddings calls bypassed team rate limits, pre-execution budget reservation, and usage ledger settlement; failed evaluation runs did not reliably persist `status="failed"`.
- **Root Cause:** `run_evaluation` in `backend/gateway/prompts.py` invoked the provider adapter directly without `RequestRecorder` or `enforce_rate_limit`, and `embeddings` in `backend/gateway/providers.py` did not perform team rate-limit checks, budget reservation, or token ledger settlement.
- **Files Changed:** `backend/gateway/prompts.py`, `backend/gateway/providers.py`.
- **Fix Implemented:**
  - `POST /admin/v1/evaluations/runs`: Added team-scope validation, rate limiting scoped to `eval_team:{team_id}` (or `eval_admin:{user.id}` for deliberately exempt admin-only global dataset runs), budget reservation/settlement via `RequestRecorder`, `max_completion_tokens` enforcement, and `status="failed"` persistence on run errors.
  - `POST /v1/embeddings`: Added Redis rate limiting (`scope="embeddings"`, `fail_policy="degraded_local"`), team budget reservation/settlement via `RequestRecorder`, and usage ledger recording.
  - Deliberately exempt administrative read/config endpoints (e.g., `GET /admin/v1/overview`, `PUT /admin/v1/providers/{provider}`) remain admin-RBAC-gated and do not incur LLM token spend.
- **Security Implication:** Prevents evaluation runs and embedding requests from acting as unmetered budget/rate-limit bypass vectors.

### 1.2 Redis Rate Limiter Failure Policy
- **Finding:** The Redis sliding-window limiter defaulted to `fail_mode="open"`, silently leaving expensive or sensitive endpoints unrestricted during Redis outages.
- **Root Cause:** `enforce_rate_limit` treated all endpoints uniformly instead of distinguishing security-critical/costly paths from low-risk reads.
- **Files Changed:** `backend/gateway/config.py`, `backend/gateway/ratelimit.py`.
- **Fix Implemented:**
  - Added `FailurePolicy = Literal["closed", "degraded_local", "open"]`, `Settings.rate_limit_degraded_cap` (`TAP_RATE_LIMIT_DEGRADED_CAP`, default `20`), per-process `_emergency = MemoryRateLimiter()`, and `scope` / `fail_policy` parameters on `enforce_rate_limit()` plus `is_blocked()`.
  - High-risk auth paths (login throttling) fail closed/strictly locally, gateway chat/embeddings fall back to capped per-process `degraded_local` enforcement, and health/readiness endpoints remain available.
- **Operational Recovery:** When Redis recovers, sliding-window enforcement resumes automatically without manual restart; while degraded, per-process caps bound spend/abuse across workers.

### 1.3 Authentication Hardening (Brute-Force Protection & Logout Revocation)
- **Finding:** Repeated failed login attempts lacked throttling, password hashing ran inline on the event loop, and `POST /api/auth/logout` did not revoke issued JWTs prior to expiry.
- **Root Cause:** JWTs carried no `jti` claim, no revocation store existed, and login lacked per-(IP, email) / per-IP failure tracking.
- **Files Changed:** `backend/gateway/control_auth.py`, `backend/migrations/versions/0008_phase2_auth_hardening.py`.
- **Fix Implemented:**
  - Added `revoked_tokens` table (`jti`, `expires_at`, `revoked_at`) in migration `0008` and JWT `jti` claim generation.
  - Added async scrypt helpers (`hash_password_async`, `verify_password_async`), `revoke_token()`, `is_token_revoked()`, and Redis + PostgreSQL revocation check `_check_jti_revoked()` on token verification.
  - Added failed-login lockout keyed by `(IP, email)` (`limit=5, window=300`) plus a higher per-IP ceiling (`limit=20, window=300`) so attackers cannot trivially lock out legitimate users from other IPs.
  - `POST /api/auth/logout` now persists the JWT `jti` revocation across Redis and PostgreSQL until token expiry.
- **Security Implication:** Compromised or logged-out JWTs cannot be reused, and password brute-forcing is throttled without enabling cross-IP account-lockout DoS.

### 1.4 Provider Configuration Persistence & Runtime Reload (`PUT /admin/v1/providers/{provider}`)
- **Finding:** Admin provider configuration updates wrote overrides to `provider_configs`, but `ProviderRegistry` only loaded environment variables at startup (`build_registry`), leaving runtime routing stale until restart.
- **Root Cause:** No runtime reload path or startup override loader connected `provider_configs` to `ProviderRegistry`.
- **Files Changed:** `backend/gateway/providers.py`, `backend/gateway/admin.py`, `backend/gateway/main.py`, `backend/tests/unit/conftest.py`.
- **Fix Implemented:**
  - Added `unregister` / `replace` methods on `ProviderRegistry`, `apply_provider_overrides()`, and startup `load_provider_overrides()` wired into `lifespan` in `main.py`.
  - Updated `PUT /admin/v1/providers/{provider}` to validate base URLs and model catalog entries, persist configuration to `provider_configs`, reload runtime `ProviderRegistry` immediately via `apply_provider_overrides()`, and return `{"provider": provider, "updated": True, "reloaded": True}` without exposing API keys in responses or logs.
- **Security Implication:** Admin model/routing updates take effect consistently across runtime routing and persist across restarts without leaking secrets.

### 1.5 Background Reservation Recovery (`ReservationReaper`)
- **Finding:** `reap_expired_reservations` existed only as an opportunistic hook, risked multi-instance race conditions, and did not cleanly transition abandoned `in_progress` requests/attempts.
- **Root Cause:** No atomic row claim or periodic background reaper task existed.
- **Files Changed:** `backend/gateway/usage.py`, `backend/gateway/config.py`, `backend/gateway/main.py`.
- **Fix Implemented:**
  - Rewrote `SqlUsageLedger.reap_expired_reservations()` to atomically claim expired active reservations via `UPDATE ... RETURNING`, emit `budget_events`, and mark stuck `in_progress` requests and open attempts `interrupted` without double settlement.
  - Added `ReservationReaper` background loop wired into `main.py` lifespan, controlled by `Settings.reservation_reap_interval_seconds` (default `30.0`).
- **Security/Reliability Implication:** Multiple application workers can safely run `ReservationReaper` concurrently without double-reaping or leaving abandoned reservations stuck permanently.

### 1.6 Dashboard Performance (`GET /admin/v1/overview`)
- **Finding:** `GET /admin/v1/overview` loaded raw request rows into memory and computed counts, latencies, and percentiles in Python.
- **Root Cause:** Missing SQL aggregate query in `tracing.py`.
- **Files Changed:** `backend/gateway/tracing.py`.
- **Fix Implemented:** Rewrote `get_overview` to compute request counts (`count().filter(...)`), cost/token sums, and latency percentiles (`percentile_cont(0.5)` / `percentile_cont(0.95)`) directly in PostgreSQL while preserving team isolation and fetching only `.limit(15)` recent request rows.
- **Performance/Reliability Implication:** Prevents memory exhaustion on large request histories while keeping team-scoped filtering intact.

### 1.7 Multi-Worker Atomic Admin Bootstrap
- **Finding:** `_BOOTSTRAP_LOCK` only serialized bootstrap requests within a single Python process; multiple application workers could race to create concurrent first admins.
- **Root Cause:** No database-level singleton lock backed bootstrap creation.
- **Files Changed:** `backend/migrations/versions/0008_phase2_auth_hardening.py`, `backend/gateway/control_auth.py`.
- **Fix Implemented:** Added singleton table `auth_bootstrap` (`id INTEGER PRIMARY KEY CHECK (id = 1)`) and atomic `claim_bootstrap()` DB insert before creating the initial admin user. Concurrent workers racing on bootstrap fail deterministically with `409 already_bootstrapped` (or `403 bootstrap_disabled` if token invalid).

### 1.8 Trace Processor Bounded Queue & Shutdown Durability
- **Finding:** `TraceProcessor` had no bounded queue limit, lacked shutdown flush guarantees, and needed documented durability semantics.
- **Root Cause:** Unbounded queue growth risk under sustained load and missing drain behavior on shutdown.
- **Files Changed:** `backend/gateway/tracing.py`.
- **Fix Implemented:** Configured `TraceProcessor` with `maxsize=2048`, `dropped_count` metric on queue saturation, `failed_count` exception tracking, a 5s bounded `flush()` during shutdown so queued traces drain without blocking request accounting, and an explicit durability docstring clarifying best-effort in-process queuing vs. synchronous PostgreSQL request ledger writes.

---

## 2. Files Changed & Created (Cumulative Phase 1 + Phase 2 Working Tree)

- **New migration:** [0008_phase2_auth_hardening.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/migrations/versions/0008_phase2_auth_hardening.py)
- **Backend core modified (Phase 2 focus):**
  - [config.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/config.py)
  - [ratelimit.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/ratelimit.py)
  - [control_auth.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/control_auth.py)
  - [usage.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/usage.py)
  - [providers.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/providers.py)
  - [admin.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/admin.py)
  - [prompts.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/prompts.py)
  - [tracing.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/tracing.py)
  - [main.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/main.py)
  - *(Phase 1 modified files also present in working tree: `cache.py`, `chat.py`, `execution.py`, `refund_agent.py`, `.env.example`, frontend auth/login files)*
- **Tests added / updated in Phase 2:**
  - [test_phase2_hardening.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/tests/unit/test_phase2_hardening.py) — 8 unit tests:
    - `test_redis_rate_limiter_endpoint_policies_and_degraded_cap`
    - `test_embeddings_enforce_rate_limit_budget_and_record_usage`
    - `test_login_bruteforce_protection_and_logout_token_revocation`
    - `test_concurrent_bootstrap_allows_exactly_one_admin`
    - `test_provider_overrides_update_runtime_registry_and_catalog`
    - `test_reservation_reaper_handles_expiry_and_errors`
    - `test_trace_processor_queue_saturation_and_shutdown_flush`
    - `test_eval_run_enforces_team_budget_and_records_failed_runs`
  - [test_phase2_stack.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/tests/integration/test_phase2_stack.py) — 4 live PostgreSQL (`pgvector`) + Redis integration tests:
    - `test_atomic_bootstrap_and_jwt_revocation_in_postgres`
    - `test_redis_rate_limiter_lua_script_and_pgvector_cache_isolation`
    - `test_concurrent_reap_and_overview_sql_aggregation`
    - `test_schema_repair_and_provider_reload_against_live_postgres`
  - [test_stack.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/tests/integration/test_stack.py) (updated Alembic head expectation to `"0008"`)
  - [conftest.py](file:///C:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/tests/unit/conftest.py)

---

## 3. Actual Test & Verification Results

### 3.1 Backend Quality Gates & Unit + Integration Suite (`.\scripts\check.ps1 -Integration`)
Executed against disposable WSL2 Docker containers defined in `deploy/compose.test.yaml` (`tap-test-postgres-1` on `127.0.0.1:55432` and `tap-test-redis-1` on `127.0.0.1:56379`, both torn down with `down -v` after testing):

- `python -m ruff check .`: **All checks passed!**
- `python -m ruff format --check .`: **69 files already formatted**
- `python -m mypy`: **Success: no issues found in 29 source files**
- `python -m pytest -q` (unit suite): **461 passed, 44 deselected in 86.24s**
- `python -m pytest -q -m integration` (PostgreSQL + pgvector + Redis suite): **42 passed, 2 skipped, 461 deselected in 10.94s**
  - **Skipped details (verified via `-rs`):**
    1. `tests\integration\test_stack.py:72: postgres is not using TLS` (`test_untrusted_certificate_is_rejected[postgres]`)
    2. `tests\integration\test_stack.py:72: redis is not using TLS` (`test_untrusted_certificate_is_rejected[redis]`)
  - Both skips are expected when testing against the local non-TLS `compose.test.yaml` stack (`TAP_POSTGRES_TLS=false`, `TAP_REDIS_TLS=false`). TLS rejection must still be verified against TLS-enabled Neon/managed Redis in staging/production.

### 3.2 Frontend Verification (`frontend/`)
- `npm run lint` (`tsc --noEmit`): **passed**
- `npm test` (`vitest run`): **2 passed** (`src/test/app.test.tsx`, 1 file, 2 tests)
- `npm run build` (`tsc -b && vite build`): **passed** (`dist/` built in 2.71s)

---

## 4. Remaining Blockers & Readiness Assessment

### Remaining Blockers Before Live Production / Demo Sign-off
1. **Live Backup LLM Credentials:** `.env` (and target Render environment) still requires user-configured `TAP_GEMINI_API_KEY`, `TAP_GEMINI_MODELS`, and `TAP_FALLBACK_MODELS` so real Groq -> Gemini failover and the Refund Agent can be verified against live upstream APIs.
2. **Managed Cloud Deployment Execution:** Neon (`pgvector` + migrations `0001`–`0008`), managed Redis (TLS), Render backend, and Vercel frontend deployments remain unexecuted awaiting authorization.
3. **TLS Rejection Integration Check & 10x Load Test:** The 2 skipped TLS certificate tests require TLS-enabled Postgres/Redis targets, and a 10x traffic load test against staging infrastructure should run post-deploy.

### Updated Competition Readiness Assessment
- **Verified Core Score:** **94 / 100** (up from 72 original -> 84 Phase 1 -> 94 Phase 2; see [INDIA_AI_OPEN_ROUND2_REQUIREMENTS_AUDIT.md](INDIA_AI_OPEN_ROUND2_REQUIREMENTS_AUDIT.md) Section 10 for the category breakdown).
- **Readiness Classification:** **4. DEMO READY (Code & Integration Verified; Pending Live Keys & Cloud Deployment)** — All core subsystems, database migrations (`0001`–`0008`), concurrency/budget invariants, security controls, pgvector cache isolation, Redis Lua rate limiting, SQL telemetry aggregation, and unit + integration tests are verified end-to-end against real PostgreSQL (`pgvector`) and Redis.
