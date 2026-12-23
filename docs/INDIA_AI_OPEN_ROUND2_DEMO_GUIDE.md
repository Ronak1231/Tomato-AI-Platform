# India AI Open Round 2 — Live Demonstration Guide

Use this runbook to demonstrate every core Tomato AI Platform capability reliably. Never commit or paste real `.env` secrets into slides or logs.

---

## 1. Pre-Demo Environment Setup

### Required Environment Variables (Gateway)
Ensure `.env` (local) or Render secret settings (hosted) include **both** Groq and Gemini backup so fallback/chaos demos succeed:
- `TAP_ENVIRONMENT=development` (or `production` on Render)
- `TAP_POSTGRES_HOST`, `TAP_POSTGRES_USER`, `TAP_POSTGRES_PASSWORD`, `TAP_POSTGRES_DB` (Neon)
- `TAP_REDIS_HOST`, `TAP_REDIS_PORT`, `TAP_REDIS_USERNAME`, `TAP_REDIS_PASSWORD` (Upstash/Redis Cloud)
- `TAP_API_KEY_PEPPER` (≥ 32 chars), `TAP_ADMIN_JWT_SECRET` (≥ 32 chars)
- `TAP_GROQ_API_KEY`, `TAP_GROQ_MODELS=openai/gpt-oss-20b`
- `TAP_GEMINI_API_KEY`, `TAP_GEMINI_MODELS=gemini-2.0-flash`
- `TAP_DEFAULT_PROVIDER=groq`, `TAP_DEFAULT_MODEL=openai/gpt-oss-20b`
- `TAP_FALLBACK_MODELS={"openai/gpt-oss-20b":{"gemini":{"model":"gemini-2.0-flash","tools":true}}}`
- `TAP_ROUTING_POLICY=cheapest`
- `TAP_ROUTE_CATALOG={"groq":{"openai/gpt-oss-20b":{"tools":true,"input_inr_per_mtok":5,"output_inr_per_mtok":15,"speed_rank":1,"quality_rank":2}},"gemini":{"gemini-2.0-flash":{"tools":true,"input_inr_per_mtok":8,"output_inr_per_mtok":30,"speed_rank":2,"quality_rank":1}}}`

### Start Locally (2 Terminals)
```powershell
# Terminal 1: Backend Gateway
.\.venv\Scripts\Activate.ps1
uvicorn gateway.main:create_app --factory --reload --no-access-log

# Terminal 2: Frontend Console
cd frontend
npm run dev
```
Open `http://localhost:5173` (or your Vercel URL).

---

## 2. Demo Accounts & Synthetic Teams

1. On first launch, open `/login` and bootstrap the admin account (e.g. `admin@tomato.internal` / strong password).
2. Go to **Teams & Keys** and create two synthetic teams:
   - **Team Alpha (Refunds):** `rpm=60`, `budget_inr=25`, `routing_policy=cheapest`, `blocked_topics=cryptocurrency,gambling`. Copy its `tap_...` key as `$TEAM_ALPHA_KEY`.
   - **Team Beta (Support):** `rpm=10`, `budget_inr=1`, `routing_policy=best`. Copy its `tap_...` key as `$TEAM_BETA_KEY`.

---

## 3. Core Demonstrations

### A. OpenAI-Compatible Completion & Model Listing
```powershell
$headers = @{ Authorization = "Bearer $env:TEAM_ALPHA_KEY"; "Content-Type" = "application/json" }
Invoke-RestMethod http://localhost:8000/v1/models -Headers $headers

Invoke-RestMethod -Method Post http://localhost:8000/v1/chat/completions -Headers $headers -Body (@{
  model = "auto"
  messages = @(@{ role = "user"; content = "Summarize Tomato gateway benefits in one sentence." })
} | ConvertTo-Json -Depth 4)
```

### B. SSE Streaming
```powershell
curl.exe -N -X POST http://localhost:8000/v1/chat/completions `
  -H "Authorization: Bearer $env:TEAM_ALPHA_KEY" `
  -H "Content-Type: application/json" `
  -d '{"model":"auto","stream":true,"messages":[{"role":"user","content":"Count 1 to 5."}]}'
```
Expected: `data: {...}` chunks ending with `data: [DONE]`.

### C. Provider Failure, Fallback & Chaos Header
Force primary provider failure for a single request using `X-Tomato-Chaos`:
```powershell
curl.exe -i -X POST http://localhost:8000/v1/chat/completions `
  -H "Authorization: Bearer $env:TEAM_ALPHA_KEY" `
  -H "X-Tomato-Chaos: fail-provider=groq" `
  -H "Content-Type: application/json" `
  -d '{"model":"auto","messages":[{"role":"user","content":"Say hello from backup provider."}]}'
```
Expected: HTTP `200` answered by `gemini`, visible in **Request Traces**.

### D. Circuit Breaker Demo (Unit / Chaos Verification)
Run the deterministic circuit breaker & chaos suite:
```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest tests/unit/test_resilience.py tests/unit/test_chaos.py -v
```

### E. Rate Limit & Budget Enforcement
1. Exceed Team Beta's RPM (`rpm=10`) to observe HTTP `429 rate_limit_exceeded` with `Retry-After` and `X-RateLimit-Remaining: 0`.
2. Check monthly spend and remaining balance:
```powershell
Invoke-RestMethod http://localhost:8000/v1/usage -Headers @{ Authorization = "Bearer $env:TEAM_ALPHA_KEY" }
```

### F. Semantic Cache & Isolation
1. Send identical/paraphrased requests twice from Team Alpha (`temperature: 0.0`) -> first response has `X-Tomato-Cache: MISS`, second has `X-Tomato-Cache: HIT-EXACT` or `HIT-SEMANTIC` and `0` INR cost.
2. Send `"Cancel my subscription."` followed by `"Renew my subscription."` -> both return `MISS` (no false-positive collision).
3. Send `"Check refund status for order 101"` then `"order 102"` -> both return `MISS`.
4. Send the exact cached prompt using `$TEAM_BETA_KEY` -> returns `MISS` (strict team isolation).

### G. Guardrails (PII Redaction, Blocked Topics, JSON Schema)
1. **Blocked topic:** Send `"Tell me about cryptocurrency"` with `$TEAM_ALPHA_KEY` -> HTTP `400 guardrail_blocked_topic`.
2. **PII redaction:** Send `"Call +91 9876543210 or email raj@example.in, Aadhaar 1234 5678 9012, PAN ABCDE1234F"` -> provider receives `[PHONE_REDACTED]`, `[EMAIL_REDACTED]`, `[AADHAAR_REDACTED]`, `[PAN_REDACTED]`, and **Guardrails** page logs `pii_redacted`.
3. **JSON Schema:** Send `response_format` with `type: "json_schema"` -> validated automatically before returning.

### H. Prompt Registry & Evaluations
1. Open **Prompt Registry** -> create prompt `refund-triage` (v1) -> save a new draft (v2) -> publish v2 -> rollback to v1 in one click.
2. Open **Evaluations** -> create a golden dataset -> execute a run comparing `openai/gpt-oss-20b` vs `gemini-2.0-flash` -> inspect accuracy, latency, and INR cost.

### I. Observability & Reference Refund-Resolution Agent
1. Open **Refund Agent** in the UI.
2. Select `ORD-1001` (Cold Pizza, ₹649, delivered today) -> paste `$TEAM_ALPHA_KEY` -> click **Run Refund Agent**.
3. Optionally select `Simulate Chaos Failure: fail-provider=groq` to demonstrate the tool-calling agent seamlessly failing over to Gemini through the gateway.
4. Open **Request Traces** and **Platform Overview** to inspect latency (`p50`/`p95`), token counts, INR spend, tool calls, and attempt history.
