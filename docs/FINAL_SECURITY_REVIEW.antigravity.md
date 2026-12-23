# Final Security Review — Tomato AI Platform

**Review date:** 2026-12-23  
**Scope:** Backend (`backend/gateway/`, `backend/migrations/`), Frontend (`frontend/src/`), Deployment (`deploy/`, `render.yaml`, `frontend/vercel.json`, `.github/workflows/ci.yml`), Environment configuration.

---

## 1. Security Controls Implemented & Verified

| Domain | Implementation | Verification / Notes |
|---|---|---|
| **Gateway API-Key Storage** | `tap_<12-hex-prefix>_<secret>` hashed with HMAC-SHA256 (`TAP_API_KEY_PEPPER`, ≥ 32 chars). Constant-time comparison (`hmac.compare_digest`). | Unit & integration tested; plaintext key returned only at creation/rotation. |
| **Control-Plane Password Hashing** | `hashlib.scrypt` (`n=16384, r=8, p=1`) with per-user 16-byte random salt (`scrypt$...`). | Unit tested (`test_password_hashing_and_jwt_roundtrip`). |
| **Session Tokens & RBAC** | HMAC-SHA256 signed JWTs (`HS256`) with expiry validation; `admin` vs `team_user` roles enforced via `require_admin` and `resolve_team_scope`. | Team users cannot create teams, view other teams, create users, or read audit logs. |
| **Browser Storage & Secrets** | Session JWT stored in `sessionStorage` (cleared on logout and 401); provider API keys, DB passwords, Redis passwords, and peppers are never exposed to `VITE_*` or `/admin/v1/providers`. | Verified in frontend code & `/admin/v1/providers` response schema. |
| **CORS** | Explicit `TAP_CORS_ORIGINS` allowlist in production (`CORSMiddleware`); dev-only localhost fallback when `TAP_ENVIRONMENT != "production"`. | Configured in `gateway/main.py` and `render.yaml`. |
| **SQL Injection** | Parameterized SQLAlchemy Core queries throughout; pgvector literals passed as bind parameters (`CAST(:vec AS vector(128))`). | Verified across all `Sql*Store` modules. |
| **Input & Body Size Limits** | Strict Pydantic `extra="forbid"` models; `BodyLimitMiddleware` enforces `TAP_MAX_REQUEST_BODY_BYTES` (default 1 MiB) before parsing JSON. | Tested in `test_hardening.py`. |
| **SSRF & Transport Security** | Remote provider base URLs must use `https://` (`http://` allowed only on loopback). Remote PostgreSQL and Redis hosts enforce TLS with certificate & hostname verification. | Tested in `test_hardening.py`, `test_tls.py`, `test_stack.py`. |
| **Rate Limiting & Budgets** | Atomic Redis Lua sliding-window RPM per API key (`429` + `Retry-After`) with configurable `open`/`closed` Redis fail mode; atomic PostgreSQL `FOR UPDATE` monthly INR/token reservations with expiry reaping. | Tested in `test_budgets_ratelimit.py` and `test_usage_store.py`. |
| **Guardrails (M5)** | Pre-provider PII redaction (email, phone, Aadhaar, PAN), blocked topics enforcement, heuristic prompt-injection controls (`flag` or `block`), JSON Schema output validation with 1 repair retry. | Tested in `test_guardrails_cache_providers.py`. |
| **Semantic Cache Isolation (M4)** | Cache keys partitioned by `team_id`, `model`, `response_format`, and redacted messages; literal-identifier equality guard prevents `order 101` vs `order 102` cross-hits. | Tested in `test_guardrails_cache_providers.py`. |
| **Logging & Error Sanitization** | `structlog` JSON logs omit headers, query strings, and request bodies; `httpx`/`openai` loggers capped at `WARNING`; `ApiError` & `RequestValidationError` never echo provider errors or stack traces. | Tested in `test_logging.py`, `test_m1.py`. |
| **Migration Safety** | `gateway/migration_guard.py` blocks Alembic against any remote host unless `TAP_ALLOW_REMOTE_MIGRATION` matches `TAP_POSTGRES_HOST` in the shell environment (never `.env`). | Tested in `test_migration_guard.py`. |

---

## 2. Residual Risks & Operational Requirements

1. **Prompt Injection Is Risk-Reduced, Not Eliminated:** Heuristic pattern detection (`gateway/guardrails.py`) catches common override/exfiltration phrasing (`ignore previous instructions`, `<|im_start|>system`, etc.), but novel adversarial jailbreaks cannot be 100% eliminated at the proxy layer. Teams handling high-risk actions should pair guardrails with least-privilege tool checks (as demonstrated in `gateway/refund_agent.py` where `issue_refund` enforces server-side INR caps and delivery windows).
2. **Per-Process Circuit Breakers:** `CircuitBreakers` state lives in memory per gateway worker. With multiple Render instances, each instance opens/closes its own breaker independently.
3. **Evaluation Hooks (`TAP_EVAL_HOOKS_ENABLED`):** Must remain `false` in production unless explicitly conducting unauthenticated grader evaluations with `TAP_EVAL_HOOKS_ALLOW_PRODUCTION=true`.
4. **Control-Plane JWT Storage:** Storing JWTs in `sessionStorage` protects against persistence across browser sessions, while remaining exposed to XSS if third-party scripts were introduced; keep CSP strict and dependencies audited.
5. **Untracked Local Archives:** `tomato-ai-platform.zip`, `m3-pre/`, `phase5b-pre/`, and `logs/` remain in the local workspace and are excluded via `.gitignore`. Do not force-add them to Git.
6. **Live Integration & Dependency Audit:** Local machine lacks Docker; Alembic migrations `0001`–`0007` and integration tests must run in GitHub Actions CI (`deploy/compose.test.yaml`) and against a separate development Neon project before production migration.
