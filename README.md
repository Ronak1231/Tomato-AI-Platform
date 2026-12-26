# Tomato AI Platform

**Enterprise LLM Gateway & Control Plane** — Centralized OpenAI-compatible proxy, routing, resilience, budgets, rate limits, semantic caching, guardrails, observability, prompt registry, evaluations, and a reference refund-resolution agent.

---

## Architecture

```
Developers / Product Teams / Refund Agent
        |
        v  (OpenAI SDK: /v1/chat/completions, /v1/models, /v1/embeddings, /v1/usage)
Render FastAPI Gateway  <---  Vercel React/TS Console (/api/auth/*, /admin/v1/*)
   |        |
   |        +---> Guardrails (PII redaction, blocked topics, prompt-injection checks, JSON schema repair)
   |        +---> Semantic Cache (Redis exact + Neon pgvector similarity)
   |        +---> Rate Limiter (Redis Lua sliding-window RPM)
   |        +---> Usage & Budgets (Neon PostgreSQL atomic INR/token reservations + ledger)
   |        +---> Resilient Executor (retries, fallback, circuit breakers, deadlines, chaos)
   |
   +---> OpenAI | Groq | Anthropic | Google Gemini | Mistral
```

---

## Capabilities Implemented

- **OpenAI-Compatible Data Plane:** `POST /v1/chat/completions` (streaming SSE, tool calling, `response_format`), `GET /v1/models`, `POST /v1/embeddings`, `GET /v1/usage`.
- **Multi-Provider Routing & Resilience (M1–M2):** 5 providers (`openai`, `groq`, `anthropic`, `gemini`, `mistral`), global & per-team routing policies (`cheapest`, `fastest`, `best`), fallback chains, retries with jitter, `Retry-After`, per-process circuit breakers, client disconnect cancellation, and `X-Tomato-Chaos: fail-provider=<name>`.
- **Usage Ledger, Budgets & Rate Limiting (M3):** Logical request + attempt ledger (`usage_requests`, `usage_attempts`), INR pricing snapshots, atomic monthly INR & token reservations with expiry reaping, Redis Lua sliding-window per-key RPM (`429` + `Retry-After`).
- **Semantic Caching (M4):** Team-isolated Redis exact match + PostgreSQL pgvector cosine similarity cache with literal-identifier mismatch protection, TTL, bypass headers (`Cache-Control: no-cache`, `X-Tomato-Cache: bypass`), and zero-cost cache hit accounting.
- **Guardrails & Security (M5 + Hindi PII):** Pre-provider PII redaction (email, phone, Aadhaar, PAN, plus Devanagari/Hindi & Hinglish names, addresses, and Devanagari digits), blocked topics, heuristic prompt-injection checks, JSON Schema output validation with 1 automatic repair retry, and `guardrail_events` logging.
- **Observability & Tracing (M6):** Request/attempt traces, p50/p95 latency, error/fallback/cache metrics, async background `TraceProcessor`, and `X-Request-ID` correlation.
- **Prompt Registry & Evaluations (M7):** Versioned templates with `{{variable}}` extraction, publish/rollback, golden datasets, and model/version evaluation runs.
- **Control Plane & RBAC (M8):** Scrypt password hashing, HMAC-SHA256 JWT sessions, `admin` & `team_user` roles, team/key management & rotation, provider catalog, and administrative audit logs.
- **Reference Refund-Resolution Agent (M9):** Mock orders database (`refund_orders`) and tool-calling agent (`lookup_order`, `check_refund_policy`, `issue_refund`, `escalate_ticket`) routing exclusively through Tomato Gateway.
- **Shadow Traffic & A/B Routing (`gateway/experiments.py`):** Non-blocking candidate model mirroring (`/admin/v1/shadow`, `/admin/v1/shadow/report`) with response similarity & latency comparison, plus live A/B traffic splitting on `"model": "auto"` (`/admin/v1/experiments`) with p95 latency, error-rate, cost metrics, and one-click winner promotion.
- **MCP Server (`gateway/mcp_server.py`):** JSON-RPC 2.0 MCP tools (`top_spending_team`, `team_spend_summary`, `provider_usage_breakdown`) exposed via authenticated `POST /mcp` and stdio (`python -m gateway.mcp_server`), answering timezone-aware analytics such as *"Which team spent the most yesterday?"*.
- **Enterprise Frontend (`frontend/`):** React 18 + TypeScript + Vite console covering Overview, Teams & Keys, Providers & Models, Usage & Analytics, Budgets, Semantic Cache, Guardrails, Prompt Registry, Evaluations, A/B & Shadow (+ MCP Tester), Request Traces, Refund Agent, Settings, About, and a standalone Sample Client App (`/sample-app`).

---

## Load Test (G2 — 50 Concurrent SSE Streams)

Reproducible benchmark executed via [load_test_streams.py](scripts/load_test_streams.py) against an isolated loopback `uvicorn` worker over HTTP/1.1 keep-alive (measuring end-to-end client stream latency minus simulated upstream provider time):

| Scenario | Concurrency | Success / Failed | Throughput | Gateway Overhead p50 | Gateway Overhead p95 | Gateway Overhead p99 | Provider Avg |
|---|---:|---:|---:|---:|---:|---:|---:|
| **50 Concurrent Active SSE Streams** (`450ms` staggered arrival, `500ms` simulated upstream stream) | 50 | 50 / 0 | 51.94 req/s | **14.81 ms** | **19.12 ms** | **21.16 ms** | 502.76 ms |
| **50 Simultaneous Burst** (`t=0` thundering herd, `0ms` upstream, 1 Python worker) | 50 | 50 / 0 | 212.78 req/s | 153.55 ms | 232.07 ms | 233.18 ms | 0.00 ms |

Reproduce locally:

```powershell
.\.venv\Scripts\python.exe scripts\load_test_streams.py
```

*(In single-worker burst mode at `t=0`, single-process Python CPU queueing across 50 simultaneous SSE handshakes sums to ~`235 ms` wall time / `4.7 ms` per request; multi-worker deployments scale horizontally via `WEB_CONCURRENCY >= 4`.)*

---

## Quick Start (Windows PowerShell)

### Backend

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope Process Bypass
.\.venv\Scripts\Activate.ps1
cd backend
pip install -c requirements.lock -e ".[dev]"
cd ..
.\scripts\check.ps1
```

Run the API locally (requires `.env` configured with Neon/Postgres and Redis):

```powershell
uvicorn gateway.main:create_app --factory --reload --no-access-log
```

### Frontend

```powershell
cd frontend
npm install
npm run dev
```

---

## Integration Examples

### Python (`openai` SDK)

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:8000/v1",
    api_key="tap_your_prefix_your_secret",
)
response = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Summarize today's refund metrics."}],
)
print(response.choices[0].message.content)
```

### JavaScript / TypeScript

```ts
const res = await fetch("http://localhost:8000/v1/chat/completions", {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    "Authorization": "Bearer tap_your_prefix_your_secret",
  },
  body: JSON.stringify({
    model: "auto",
    messages: [{ role: "user", content: "Hello Tomato!" }],
  }),
});
const data = await res.json();
```

### curl

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer tap_your_prefix_your_secret" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello"}]}'
```

---

## Environment Configuration (`.env.example`)

Copy [`.env.example`](.env.example) to `.env` for local runs (never commit `.env`):

| Group | Variables | Purpose |
|---|---|---|
| **Database (Neon)** | `TAP_POSTGRES_HOST`, `TAP_POSTGRES_PORT`, `TAP_POSTGRES_USER`, `TAP_POSTGRES_PASSWORD`, `TAP_POSTGRES_DB`, `TAP_POSTGRES_TLS`, `TAP_ALLOW_REMOTE_MIGRATION` | Use Neon `-pooler` host for runtime (`statement_cache_size=0`) and direct host + `TAP_ALLOW_REMOTE_MIGRATION` in shell for Alembic (`0001`–`0010`). |
| **Redis (Upstash)** | `TAP_REDIS_HOST`, `TAP_REDIS_PORT`, `TAP_REDIS_USERNAME`, `TAP_REDIS_PASSWORD`, `TAP_REDIS_TLS` | Remote hosts enforce TLS + hostname verification (`degraded_local` or `closed` rate-limit policy). |
| **Auth & Security** | `TAP_API_KEY_PEPPER`, `TAP_ADMIN_JWT_SECRET`, `TAP_ADMIN_BOOTSTRAP_TOKEN`, `TAP_CORS_ORIGINS`, `TAP_TRUSTED_PROXY_CIDRS` | HMAC key pepper (`>=32` chars), JWT signing secret (`>=32` chars), bootstrap secret, and explicit CORS origin(s). |
| **Providers & Routing** | `TAP_OPENAI_*`, `TAP_GROQ_*`, `TAP_GEMINI_*`, `TAP_ANTHROPIC_*`, `TAP_MISTRAL_*`, `TAP_DEFAULT_PROVIDER`, `TAP_ROUTING_POLICY`, `TAP_FALLBACK_MODELS`, `TAP_ROUTE_CATALOG` | Provider keys, model catalogs, routing policy (`cheapest`/`fastest`/`best`), and fallback JSON map. |
| **Budgets, Cache, Guardrails** | `TAP_UNPRICED_MODEL_POLICY`, `TAP_CACHE_ENABLED`, `TAP_CACHE_SEMANTIC_ENABLED`, `TAP_CACHE_SIMILARITY_THRESHOLD`, `TAP_GUARDRAILS_ENABLED`, `TAP_GUARDRAILS_REDACT_PII` | Unknown pricing fallback/block, exact/semantic cache TTL/threshold, and PII/policy guardrails. |
| **Competition Eval Hooks** | `TAP_EVAL_HOOKS_ENABLED`, `TAP_EVAL_HOOKS_ALLOW_PRODUCTION` | Enables unauthenticated `POST /api/eval/team` and `GET /api/eval/providers` on evaluation deployments. |
| **Frontend (Vercel)** | `VITE_API_BASE_URL`, `VITE_DEMO_LOGIN_EMAIL`, `VITE_DEMO_LOGIN_PASSWORD` | Gateway URL + optional evaluator demo credential display on `/login`. |

---

## Test Logins & Evaluator Quick Verification

- **Live Frontend Console (Vercel):** `https://tomato-ai-platform-chi.vercel.app`
- **Live Gateway API (Render):** `https://tomato-ai-gateway-3eb4.onrender.com`
- **Evaluator Admin Login:** When `VITE_DEMO_LOGIN_EMAIL` and `VITE_DEMO_LOGIN_PASSWORD` are configured in Vercel, `/login` renders an **Evaluator Demo Login** card with the email, password, and a one-click **Sign In with Demo Account** button. (For fresh local setups, initialize the first admin via `/login` using `TAP_ADMIN_BOOTSTRAP_TOKEN`.)
- **End-to-End Sample Client App (`/sample-app`):** Open `https://tomato-ai-platform-chi.vercel.app/sample-app` (no login required), paste any `tap_...` team key created in **Teams & Keys**, and click **Run Quick 5-Test Suite** to verify `auto` chat, SSE streaming, exact cache `MISS -> HIT`, Hindi+English PII guardrails, and JSON schema mode against live headers (`X-Request-ID`, `X-Tomato-Cache`, `X-RateLimit-Remaining`).
- **Automated Evaluation Contract Hooks:**
  - `POST /api/eval/team` (`{"rpm", "budget_inr", "blocked_topics"}` -> `{"api_key"}`)
  - `GET /api/eval/providers` (`{"providers": [...]}`)
  - `POST /v1/chat/completions` (OpenAI-compatible, `stream: true`, `tools`, `"model": "auto"`, and `X-Tomato-Chaos: fail-provider=<name>`)

---

## Feature Status Matrix

| Category | Requirement | Status | Key Location |
|---|---|---|---|
| **M1** | OpenAI-compatible gateway, SSE streaming, tool calls, `>=2` providers, team keys | **Implemented & Verified** | `backend/gateway/chat.py`, `providers.py`, `auth.py` |
| **M2** | Per-route policy (`cheapest`/`fastest`/`best`), retries, fallback, circuit breaker, chaos header | **Implemented & Verified** | `backend/gateway/execution.py`, `resilience.py` |
| **M3** | Token + INR budgets (`FOR UPDATE`), per-key/team RPM (`429` + `Retry-After`), accurate usage ledger | **Implemented & Verified** | `backend/gateway/usage.py`, `ratelimit.py` |
| **M4** | Exact + `pgvector` semantic cache, team isolation, TTL, hit-rate metrics | **Implemented & Verified** | `backend/gateway/cache.py` |
| **M5** | PII redaction (email/phone/Aadhaar/PAN), blocked topics, JSON schema validation + repair retry | **Implemented & Verified** | `backend/gateway/guardrails.py`, `chat.py` |
| **M6** | Versioned prompts (`{{var}}`), eval datasets, model/version comparison runs, promote without deploy | **Implemented & Verified** | `backend/gateway/prompts.py`, `PromptsPage.tsx`, `EvaluationsPage.tsx` |
| **M7** | Async `TraceProcessor`, per-request traces, p50/p95 latency, error rate, spend by team dashboard | **Implemented & Verified** | `backend/gateway/tracing.py`, `DashboardPage.tsx`, `TracingPage.tsx` |
| **M8** | Refund-resolution agent with DB tools exclusively via `/v1/chat/completions` + trace visibility | **Implemented & Verified** | `backend/gateway/refund_agent.py`, `RefundAgentPage.tsx` |
| **G1** | Full Admin UI (teams, keys, budgets, policies, traces, guardrails, prompts, evals, `/sample-app`) | **Implemented & Verified** | `frontend/src/App.tsx`, `frontend/src/pages/*` |
| **G2** | 50 concurrent streams load test (`19.12 ms` p95 overhead, metrics above) | **Implemented & Verified** | `scripts/load_test_streams.py` |
| **G3** | Async candidate shadow traffic + similarity/latency comparison report | **Implemented & Verified** | `backend/gateway/experiments.py`, `ExperimentsPage.tsx` |
| **Bonus 1** | MCP server (`top_spending_team` — *"Which team spent the most yesterday?"*) over HTTP & stdio | **Implemented & Verified** | `backend/gateway/mcp_server.py` |
| **Bonus 2** | Live A/B routing experiments on `model="auto"` with p95/error/cost metrics & promotion | **Implemented & Verified** | `backend/gateway/experiments.py`, `ExperimentsPage.tsx` |
| **Bonus 3** | Hindi & Hinglish PII detection/redaction (Devanagari names, addresses, phones, digits) | **Implemented & Verified** | `backend/gateway/guardrails.py` |
| **Sec** | Phase 1 & 2 security hardening (JWT `jti` revocation on `/mcp` + PG fallback, active-key eval gate, trusted proxy CIDRs, team RPM + key caps, redacted eval/tool-call/cache/log PII, `0010` refund ownership & balance cap) | **Implemented & Verified** | `0010_refund_orders_security.py`, `test_security_phase1.py`, `test_security_phase2.py` |

---

## AI Usage Log

AI coding assistants (Antigravity / Gemini) were used strictly under engineering review and automated verification throughout development:
- **M0–M9 Architecture & Implementation:** Scaffolded FastAPI gateway adapters, SQLAlchemy Core schema/Alembic migrations (`0001`–`0010`), Lua Redis sliding-window rate limiter, `pgvector` cache lookup with antonym/identifier guards, React + TypeScript control console, and the reference refund-resolution agent.
- **Independent Audits & Security Remediation (Phases 1–2):** Identified and remediated P1 vulnerabilities (`SEC-01`–`SEC-06`: MCP JWT revocation enforcement, PostgreSQL revocation fallback, active-key gating on evaluations, trusted proxy CIDR extraction, team-scoped RPM & key caps, comprehensive PII scrubbing across evals/tool arguments/cache/logs, and team ownership + cumulative balance locking in `refund_orders`).
- **Verification Discipline:** All generated backend code was validated via `scripts/check.ps1` (`ruff check`, `ruff format`, `mypy`, `pytest` unit + isolated Docker `pgvector`/Redis integration suites) and all frontend code via `npm run lint`, `vitest`, and `vite build`. No secrets or `.env` files were committed.

---

## Documentation

- [Architecture, Data Model & Trade-offs](ARCHITECTURE.md)
- [Final Production Readiness Audit](docs/FINAL_PRODUCTION_READINESS_AUDIT.md)
- [Final Security Remediation Plan](docs/FINAL_SECURITY_REMEDIATION_PLAN.md)
- [Final Deployment Checklist](docs/FINAL_DEPLOYMENT_CHECKLIST.md)
- [API Contract & Reference](docs/api-contract.md)
- [Development Setup](docs/development-setup.md)
- [Testing](docs/testing.md)
- [Deployment (Neon, Render, Vercel, Redis)](docs/deployment.md)
- [Live Demonstration Guide](docs/INDIA_AI_OPEN_ROUND2_DEMO_GUIDE.md)
