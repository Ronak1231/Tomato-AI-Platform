# API Contract & Reference

## Data Plane (OpenAI-Compatible Gateway)

Authenticate with `Authorization: Bearer tap_<prefix>_<secret>`.

| Method & Path | Purpose |
|---|---|
| `POST /v1/chat/completions` | Chat completions, SSE `stream: true`, tool calling, `response_format` (`json_object` / `json_schema`), `auto` & policy routing, fallback, guardrails, semantic cache, budgets, and RPM rate limiting. |
| `GET /v1/models` | Lists configured models across registered providers (`openai`, `groq`, `anthropic`, `gemini`, `mistral`). |
| `POST /v1/embeddings` | Returns deterministic 128-dim float embeddings (`{"object":"list","data":[...]}`). |
| `GET /v1/usage?month=YYYY-MM` | Returns team-scoped monthly INR expenditure, token consumption, remaining budgets, and provider/model breakdown. |

### Gateway Headers
- `X-Tomato-Chaos: fail-provider=<name>`: excludes `<name>` for this request only without tripping its circuit breaker.
- `X-Tomato-Cache: bypass` or `Cache-Control: no-cache` / `no-store`: bypasses cache lookup/write.
- Response headers: `X-Request-ID`, `X-Tomato-Cache` (`HIT-EXACT`, `HIT-SEMANTIC`, `MISS`), `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `Retry-After` (on HTTP `429`).

---

## Operations & Evaluation Hooks

| Method & Path | Purpose |
|---|---|
| `GET /health/live` | Process liveness (`200 ok`). |
| `GET /health/ready` | PostgreSQL & Redis readiness (`200` or `503`). |
| `GET /version` | Service name and version. |
| `POST /api/eval/team` | Creates an evaluation team & returns `{"api_key": "..."}` (only when `TAP_EVAL_HOOKS_ENABLED=true`). |
| `GET /api/eval/providers` | Returns active provider names accepted by `X-Tomato-Chaos`. |

---

## Control Plane & Authentication

Authenticate with `Authorization: Bearer <jwt>` from `POST /api/auth/login` or `POST /api/auth/bootstrap`.

- **Auth (`/api/auth/*`):** `GET /status`, `POST /bootstrap`, `POST /login`, `POST /logout`, `GET /me`.
- **Teams & Keys (`/admin/v1/teams*`):** List, create, inspect, update budgets/RPM/routing/guardrails, deactivate, issue/rotate/revoke keys.
- **Providers (`/admin/v1/providers*`):** List status, circuit-breaker state, model catalog, pricing (no secrets returned), update provider config.
- **Observability & Usage (`/admin/v1/overview`, `/admin/v1/traces`, `/admin/v1/traces/{id}`, `/admin/v1/usage`, `/admin/v1/budgets`):** KPIs, p50/p95 latency, paginated traces, attempt chains, monthly balances.
- **Cache & Guardrails (`/admin/v1/cache/stats`, `/admin/v1/cache/invalidate`, `/admin/v1/guardrails/events`):** Cache management and security event history.
- **Prompts & Evaluations (`/admin/v1/prompts*`, `/admin/v1/evaluations/*`):** Versioned prompts, publish/rollback, golden datasets, and model/version evaluation runs.
- **Refund Agent (`/admin/v1/refund-agent/orders`, `/resolve`, `/reset`):** Reference tool-calling agent routing through Tomato Gateway.
- **Governance (`/admin/v1/users`, `/admin/v1/audit-logs`, `/admin/v1/settings`):** RBAC user management and audit history (admin-only for user creation and audit logs).
