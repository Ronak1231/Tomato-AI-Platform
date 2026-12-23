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
- **Guardrails & Security (M5):** Pre-provider PII redaction (email, phone, Aadhaar, PAN), blocked topics, heuristic prompt-injection checks, JSON Schema output validation with 1 automatic repair retry, and `guardrail_events` logging.
- **Observability & Tracing (M6):** Request/attempt traces, p50/p95 latency, error/fallback/cache metrics, async background `TraceProcessor`, and `X-Request-ID` correlation.
- **Prompt Registry & Evaluations (M7):** Versioned templates with `{{variable}}` extraction, publish/rollback, golden datasets, and model/version evaluation runs.
- **Control Plane & RBAC (M8):** Scrypt password hashing, HMAC-SHA256 JWT sessions, `admin` & `team_user` roles, team/key management & rotation, provider catalog, and administrative audit logs.
- **Reference Refund-Resolution Agent (M9):** Mock orders database (`refund_orders`) and tool-calling agent (`lookup_order`, `check_refund_policy`, `issue_refund`, `escalate_ticket`) routing exclusively through Tomato Gateway.
- **Enterprise Frontend (`frontend/`):** React 18 + TypeScript + Vite console covering Overview, Teams & Keys, Providers & Models, Usage & Analytics, Budgets, Semantic Cache, Guardrails, Prompt Registry, Evaluations, Request Traces, Refund Agent, and Settings.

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
