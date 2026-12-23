# Final Project Audit — Tomato AI Platform

**Audit date:** 2026-12-23  
**Source of truth:** `C:\Users\Admin\Documents\BackUp\Projects\tomato-ai-platform`  
**Git baseline:** Single commit `1026745 M0: Initialize project architecture`; all M1, M2, and M3 Stage 1 work is currently uncommitted in the working tree.

---

## 1. Current Architecture

The repository currently implements a single FastAPI service (`backend/gateway/`) backed by PostgreSQL + pgvector (`asyncpg` + SQLAlchemy 2 Core + Alembic) and Redis (`redis.asyncio`).

- **Application factory:** `backend/gateway/main.py` wires `BodyLimitMiddleware`, `RequestContextMiddleware` (`X-Request-ID`, structured JSON logging via `structlog`), OpenAI-style error handlers, health/version endpoints, `POST /v1/chat/completions`, and optional `/api/eval/*` hooks.
- **Database schema (migrations `0001`–`0004`):**
  - `0001`: `CREATE EXTENSION IF NOT EXISTS vector`
  - `0002`: `teams`, `api_keys`
  - `0003`: `teams.routing_policy` + mutually exclusive check constraint against `default_provider`/`default_model`
  - `0004`: `usage_requests`, `usage_attempts` (with pricing snapshots, cost basis, token checks, and `budget_month` day-1 constraint)
- **Local environment & verification:**
  - Windows 11, Python 3.11.4 (`.venv`), Node.js/npm available. Docker, `psql`, `gh`, `vercel`, `render`, and `playwright` CLIs are not installed locally.
  - `.\scripts\check.ps1` passed on the current working tree: Ruff lint, Ruff format (50 files), mypy (21 source files), and `pytest` (425 unit tests passed; 38 integration tests deselected).

---

## 2. Existing Capabilities (Verified in Code)

| Area | Status | Notes |
|---|---|---|
| Core HTTP gateway | Implemented & unit-tested | `/health/live`, `/health/ready`, `/version`, `X-Request-ID`, 1 MiB `BodyLimitMiddleware`, JSON error shaping |
| Auth (Gateway data plane) | Implemented & unit-tested | `tap_<prefix>_<secret>` HMAC-SHA256 with `TAP_API_KEY_PEPPER`, key revocation, team active check, best-effort `last_used_at` |
| Providers (M1) | Partial (2 of 5) | `openai` and `groq` adapters via `AsyncOpenAI`; tool call support; SSE streaming; `GET /v1/models` missing |
| Routing & Resilience (M2) | Implemented & unit-tested | Global + per-team routing (`cheapest`, `fastest`, `best`), `TAP_FALLBACK_MODELS`, retries with jitter, `Retry-After`, per-process circuit breakers, request deadline, client disconnect cancellation, `X-Tomato-Chaos` |
| Usage Ledger (M3 Stage 1) | Implemented & unit-tested | `usage_requests` + `usage_attempts` lifecycle, cancellation-shielded `best_effort` settlement, `Price` decimal math, IST `budget_month`, Groq `x_groq.usage` fallback, keeps usage from `InvalidResponseError` |
| CLI & Eval Hooks | Implemented | `python -m gateway.cli` (`create-team`, `set-routing-policy`, `revoke-key`, `deactivate-team`); `/api/eval/team` & `/api/eval/providers` |
| CI & Migration Guard | Implemented (not run in GitHub yet) | `.github/workflows/ci.yml`, `gateway/migration_guard.py`, `deploy/compose.test.yaml`, `deploy/test-db-identity.sql` |

---

## 3. Missing Capabilities

1. **M3 Stage 2/3 (Budgets, Rate Limiting, Usage API):**
   - `teams.budget_inr` and `teams.rpm` are stored in PostgreSQL but never enforced.
   - No atomic monthly INR / token budget reservation, idempotent settlement, stale reservation expiry/crash recovery, or concurrent safety.
   - No Redis-backed atomic sliding-window per-API-key RPM limiter (HTTP 429 + `Retry-After` + safe Redis fallback/failure behavior).
   - No team/admin usage query API (`GET /v1/usage`, provider/model breakdown, remaining budget).
2. **M1/Providers Completeness:**
   - Missing `GET /v1/models` (OpenAI-compatible model listing).
   - Only OpenAI and Groq are wired; Anthropic, Google Gemini, and a 5th OpenAI-compatible provider (e.g., Mistral/Together/OpenRouter-style adapter) are missing.
3. **M4 Semantic Caching:**
   - No exact or semantic (embedding + similarity threshold) cache, no TTL, team isolation, invalidation, bypass (`Cache-Control` / header), zero-cost billing on cache hits, or cache statistics.
4. **M5 Guardrails & Security:**
   - No PII redaction (phone, email, Aadhaar, PAN) before provider calls or in logs/caches.
   - `teams.blocked_topics` is stored but not enforced.
   - No JSON Schema output validation with automatic repair retry.
   - No administrative audit logs.
5. **M6 Observability & Tracing:**
   - No request/attempt trace detail storage/API (latency, cache hit, fallback, guardrail events, budget events) or p50/p95 latency / error rate aggregations.
6. **M7 Prompt Registry & Evaluations:**
   - No versioned prompt templates with variables, publish/rollback, evaluation datasets, or reproducible evaluation runs comparing prompt versions and models on accuracy, latency, and cost.
7. **M8 Control Plane & Authentication:**
   - No admin/team user authentication (login, logout, session/JWT), no RBAC (`admin` vs `team_user`), no `/admin/v1/*` APIs for teams, key rotation, provider/model catalog, routing, budgets, guardrails, cache, prompts, evaluations, or traces.
   - No CORS middleware for browser frontend access.
8. **M9 Reference Refund-Resolution Agent:**
   - No mock orders database, refund tools, or agent calling the Tomato gateway.
9. **Frontend (`frontend/`):**
   - Directory is currently empty; full React + TypeScript + Vite enterprise dashboard is missing.
10. **Production Deployment Configs:**
    - `deploy/gateway.Dockerfile` hardcodes port `8000` instead of reading Render's `$PORT` (defaulting to `8000`).
    - No `render.yaml` or `frontend/vercel.json`.

---

## 4. Security Issues & Technical Debt

- **Unenforced limits:** `rpm`, `budget_inr`, and `blocked_topics` columns exist without runtime enforcement.
- **No Control Plane Auth/RBAC:** Currently only CLI or unauthenticated `/api/eval/*` (when enabled) can create teams.
- **Per-process state:** Circuit breakers (`CircuitBreakers`) and eval team creation rate limit (`eval_team_times`) are in-memory per worker process.
- **Uncommitted & backup clutter:** All M1–M3 work is uncommitted; `m3-pre/`, `phase5b-pre/`, `logs/m0-config.py`, and `tomato-ai-platform.zip` exist in the root directory.
- **CLI validation gap:** `create-team --default-model` does not check whether the model exists in configured providers.
- **Stream total duration:** Streams have no post-first-chunk overall ceiling beyond provider socket read timeout.
- **Stale docs:** `README.md`, `docs/architecture.md`, and `docs/api-contract.md` still describe M0 as the current state.

---

## 5. Testing Gaps

- **Integration tests:** All 38 integration tests (`test_stack.py`, `test_routing_store.py`, `test_usage_store.py`) were deselected locally because Docker/local PostgreSQL+Redis are not running on this machine. They must run in CI or against an isolated test stack.
- **Missing test suites:** No tests for budgets, concurrency reservations, Redis rate limiting, semantic cache isolation, PII redaction & JSON schema repair, tracing/metrics, prompt registry/evaluations, control plane RBAC, reference refund agent, or frontend (Vitest / Playwright).

---

## 6. Deployment Blockers

1. **Incomplete core milestones (M3 Stage 2 through M9 + Frontend).**
2. **Container & platform configuration:** Dockerfile `$PORT` support, CORS configuration, `render.yaml`, `vercel.json`.
3. **External service provisioning:** Neon (PostgreSQL + pgvector), Render (backend), Vercel (frontend), and Managed Redis (Upstash/Redis Cloud) credentials and live accounts must be connected/authorized before live deployment.
4. **Pending migrations:** Migrations `0004` and subsequent schema revisions have not been applied to any hosted Neon database.

---

## 7. Implementation Priorities

1. **M3 Stage 2 & 3:** Atomic monthly INR + token budgets (reservations, settlement, crash recovery), Redis sliding-window RPM rate limiter (429 + `Retry-After` + safe failure handling), and usage summary endpoints.
2. **Providers & Gateway Completeness:** `GET /v1/models`, `POST /v1/embeddings` (and local deterministic/provider embedding support), Anthropic, Gemini, and 5th OpenAI-compatible provider adapters.
3. **M5 Guardrails (before Cache):** PII redaction (phone, email, Aadhaar, PAN), blocked topics enforcement, JSON Schema output validation + 1 automatic repair retry, prompt-injection risk controls, audit log hooks.
4. **M4 Semantic Cache:** Exact + vector-similarity cache (Redis + PostgreSQL/pgvector or Redis vector/embedding store), team isolation, TTL, invalidation, bypass, zero-cost hit accounting, cache stats.
5. **M6 Observability & Tracing:** Request & attempt trace APIs, p50/p95 latency, error/fallback/cache metrics, async background trace/rollup worker.
6. **M7 Prompt Registry & Evaluations:** Versioned prompts, variables, publish/rollback, datasets, evaluation runs & comparisons.
7. **M8 Control Plane & RBAC Auth:** Users, password hashing, JWT/session auth, RBAC (`admin` / `team`), full `/admin/v1/*` APIs, CORS, audit log APIs.
8. **M9 Reference Refund-Resolution Agent:** Mock orders DB + refund tools + gateway-only LLM execution + live UI/API runner.
9. **Frontend (`frontend/`):** Complete React + TypeScript + Vite enterprise control plane & observability UI.
10. **QA, Security Review & Deployment:** `.\scripts\check.ps1`, frontend tests, Playwright E2E, `docs/FINAL_SECURITY_REVIEW.md`, GitHub CI/CD, Neon, Render, Vercel, Managed Redis.
