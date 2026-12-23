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

## Documentation

- [Final Project Audit](docs/FINAL_PROJECT_AUDIT.md)
- [Final Security Review](docs/FINAL_SECURITY_REVIEW.md)
- [Architecture](docs/architecture.md)
- [API Contract & Reference](docs/api-contract.md)
- [Development Setup](docs/development-setup.md)
- [Testing](docs/testing.md)
- [Deployment (Neon, Render, Vercel, Redis)](docs/deployment.md)
- [Progress Log](docs/PROGRESS.md)
