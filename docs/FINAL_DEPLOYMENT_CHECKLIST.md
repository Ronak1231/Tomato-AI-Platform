# Tomato AI Platform — Final Production Deployment Checklist

**Applies to:** `main` (`e02948d`) across GitHub Actions, Neon PostgreSQL (`pgvector`), Managed Redis (Upstash), Render (Docker Web Service), Vercel (Vite SPA), and LLM Providers.  
**Rule:** Do not run migrations or destructive tests against production from a developer machine loaded with production secrets in `.env`; always use explicit shell environment variables and verified TLS.

---

## 1. Neon PostgreSQL (`pgvector`)

- [ ] **Environment separation:** Maintain separate Neon projects for `development` and `production` in the same region as Render/Redis.
- [ ] **Role separation:** Use a migration/owner role only for Alembic runs; configure Render runtime with a least-privilege application role (DML only: `SELECT, INSERT, UPDATE, DELETE`; no DDL).
- [ ] **Endpoints:**
  - Application runtime (`TAP_POSTGRES_HOST` on Render): use the **pooled** Neon hostname (`*-pooler.*.aws.neon.tech`, port `5432`) compatible with `statement_cache_size=0` in `dependencies.py`.
  - Alembic migrations (shell session only): use the **direct** Neon hostname (without `-pooler`) and set `TAP_ALLOW_REMOTE_MIGRATION=<direct-host>`.
- [ ] **Migration sequence (`0001` through `0009`):**
  - Confirm `0001` (`pgvector`) through `0009` (`ab_experiments`, `ab_observations`, `shadow_policies`, `shadow_results`) are at `0009 (head)` via `alembic -c backend/alembic.ini current`.
  - If `ensure_tables()` created A/B/shadow tables on Neon prior to running `0009`, audit PostgreSQL constraints/indexes (`ck_ab_pct`, `ix_ab_experiments_team_active`, `ix_ab_observations_exp_variant`, `ck_shadow_pct`, `ix_shadow_results_team_created`) manually before beta. *(Update `docs/deployment.md` from `0001–0008` to `0001–0009`.)*
- [ ] **Backups & TLS:** Verify Neon branch/point-in-time snapshot before running migrations; verify `use_postgres_tls` stays `True` (never set `TAP_POSTGRES_TLS=false`).

---

## 2. Managed Redis (Upstash / Redis Cloud)

- [ ] **Provisioning:** TLS-enabled endpoint in the same region as Render.
- [ ] **Environment variables on Render:**
  - `TAP_REDIS_HOST=<host>.upstash.io`
  - `TAP_REDIS_PORT=6379`
  - `TAP_REDIS_USERNAME=default`
  - `TAP_REDIS_PASSWORD=<secret>`
- [ ] **TLS verification:** Automatic for non-local hosts (`ssl=True`, `ssl_cert_reqs="required"`, hostname verification on); confirm `/health/ready` reports `"redis":"ok"`.
- [ ] **Rate-limit policy review:** Decide whether sensitive endpoints should remain `"degraded_local"` or switch `TAP_RATE_LIMIT_FAIL_MODE=closed` during Redis outages.

---

## 3. Render Backend Web Service

- [ ] **Service definition (`render.yaml` / `deploy/gateway.Dockerfile`):**
  - Runtime: Docker, Dockerfile `./deploy/gateway.Dockerfile`, Build Context `./backend`.
  - Health check path: `/health/live` (confirmed non-DB liveness check; does not wake sleeping Neon).
  - Readiness verification: `GET https://<render-url>/health/ready` returns `200 {"status":"ok","dependencies":{"postgres":"ok","redis":"ok"}}`.
- [ ] **Required environment variables (Render secret store, never committed):**
  - `TAP_ENVIRONMENT=production`
  - `TAP_DEPENDENCY_TIMEOUT_SECONDS=10` (accommodates Neon/Upstash cold wakeups; code default is `2.0` if omitted)
  - `TAP_API_KEY_PEPPER` (≥ 32 random chars; rotating invalidates existing `tap_` keys)
  - `TAP_ADMIN_JWT_SECRET` (≥ 32 random chars; set explicitly—do not rely on pepper fallback)
  - `TAP_CORS_ORIGINS=https://<your-frontend>.vercel.app` (never `*`; empty disables CORS in production)
  - **Bootstrap:** Remove `TAP_ADMIN_BOOTSTRAP_TOKEN` / `TAP_ADMIN_BOOTSTRAP_PASSWORD` after verifying initial admin login (`GET /api/auth/status` confirms `"needs_bootstrap":false`).
  - **Competition eval hooks:** Keep `TAP_EVAL_HOOKS_ENABLED=false` and `TAP_EVAL_HOOKS_ALLOW_PRODUCTION=false` on commercial deployments; enable both **only** on isolated judge evaluation deployments.
- [ ] **Multi-worker caution:** Render Free tier defaults to `WEB_CONCURRENCY=1`. Do **not** increase `WEB_CONCURRENCY > 1` until multi-worker provider config reload & shared circuit-breaker coordination (SEC-13) are addressed, or workers will diverge on `PUT /admin/v1/providers/{p}` and breaker states.
- [ ] **Supply-chain hardening (pre-production):** Pin `python:3.11-slim` by immutable SHA256 digest in `deploy/gateway.Dockerfile`.

---

## 4. Vercel Frontend SPA

- [ ] **Project settings (`frontend/vercel.json`):** Root Directory `frontend`, Build Command `npm run build`, Output Directory `dist`, SPA rewrite `/(.*) -> /index.html`.
- [ ] **Environment variables:**
  - `VITE_API_BASE_URL=https://<your-render-service>.onrender.com`
  - Demo deployments only: `VITE_DEMO_LOGIN_EMAIL` / `VITE_DEMO_LOGIN_PASSWORD` (leave unset on private/production deployments).
- [ ] **Secret hygiene:** Confirm zero database, Redis, pepper, JWT, or LLM provider keys appear in any `VITE_*` variable or built bundle.

---

## 5. LLM Providers & Routing Policies

- [ ] **Configured credentials (Render Env Only):** Set API key + comma-separated model IDs for at least two active providers (e.g., `TAP_GROQ_API_KEY` + `TAP_GROQ_MODELS`, and `TAP_GEMINI_API_KEY` + `TAP_GEMINI_MODELS` or OpenAI/Anthropic/Mistral).
- [ ] **Routing & Fallback (`TAP_ROUTING_POLICY`, `TAP_ROUTE_CATALOG`, `TAP_FALLBACK_MODELS`):**
  - Ensure every active provider has priced/ranked entries in `TAP_ROUTE_CATALOG` (including `"tools": true` on tool-capable models) and valid JSON in `TAP_FALLBACK_MODELS`.
  - Verify live failover with `X-Tomato-Chaos: fail-provider=<primary>` before claiming multi-provider resilience live.
- [ ] **Unpriced model policy:** Set `TAP_UNPRICED_MODEL_POLICY` explicitly (`estimate` vs `block`, once SEC-08 is fixed).

---

## 6. GitHub CI & Pre-Release Verification

- [ ] **Workflow (`.github/workflows/ci.yml`):** Ensure all 3 jobs pass on `main` and every PR:
  1. `unit` (`./scripts/check.ps1`: `ruff check`, `ruff format --check`, `mypy`, `pytest -q`)
  2. `frontend` (`npm ci`, `npm run lint`, `npm test`, `npm run build`)
  3. `integration` (`deploy/compose.test.yaml` `pgvector/pg16` + `redis:7-alpine`, `pytest -m integration -rs`)
- [ ] **TLS verification in staging:** Run TLS certificate rejection tests against TLS-enabled Postgres/Redis (these 2 tests skip in local non-TLS `compose.test.yaml`).
- [ ] **Real-stack load test:** Run load testing with real PostgreSQL, Redis, and mock upstream HTTP transport (replacing `scripts/load_test_streams.py` in-memory fakes) to measure true DB `FOR UPDATE` + Redis overhead before controlled beta.
