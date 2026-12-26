# Tomato AI Platform — Final Project Status Ledger

**Audit Date:** 2026-12-26  
**Code Baseline:** `main` (`e02948d`)  

### Classification Definitions
- **Implemented and verified:** Complete in code, actively wired, and verified via tests executed during this audit or directly observed live probes.
- **Implemented but not independently verified:** Complete in code, but live cloud execution (e.g., paid provider APIs, Neon/Redis TLS rejection, real-DB load tests) or post-Docker integration run was not executed in this read-only pass.
- **Partially implemented:** Implemented with confirmed functional, security, schema, UI, or edge-case defects documented in [FINAL_PRODUCTION_READINESS_AUDIT.md](FINAL_PRODUCTION_READINESS_AUDIT.md) and [FINAL_SECURITY_REMEDIATION_PLAN.md](FINAL_SECURITY_REMEDIATION_PLAN.md).
- **Missing:** Documented or expected capability not present in the codebase.
- **Blocked:** Depends on external credentials, paid upgrades, or user action.

---

| Feature / Component | Classification | Evidence & Notes |
|---|---|---|
| **OpenAI Chat Completions (`/v1/chat/completions`), Streaming SSE & Tool Calls** | Implemented and verified | Unit-tested in `test_m1.py`, `test_execution.py`, `test_stream_resilience.py` (`467` unit tests passing); `/v1/embeddings` has SEC-08 `"block"` policy defect. |
| **Per-Team API Key Auth (`tap_...`, HMAC-SHA256 + Pepper)** | Implemented and verified | `auth.py`, `test_hardening.py`; constant-time comparison and key revocation enforced on gateway data plane. |
| **Multi-Provider Routing (`cheapest`/`fastest`/`best`), Retries & Chaos Header** | Implemented and verified (unit); Not independently verified (live paid failover) | `providers.py`, `execution.py`, `resilience.py`, `test_chaos.py`, `test_routing.py`. Live Groq -> Gemini failover not invoked during read-only audit to avoid paid calls. |
| **Circuit Breakers (Closed/Open/Half-Open + 429 Cooldown)** | Partially implemented | Works reliably per worker (`resilience.py`), but state is process-local (diverges when `WEB_CONCURRENCY > 1`) and streams settle half-open probe on chunk 1. |
| **Usage Ledger & Atomic Monthly INR/Token Reservations** | Partially implemented | `SELECT ... FOR UPDATE` reservations + `ReservationReaper` are solid (`usage.py`), but `unpriced_model_policy="block"` allows unpriced primaries with priced fallbacks (SEC-08) and schema repair retry is unreserved (SEC-12). |
| **Redis Sliding-Window Rate Limiting** | Partially implemented | Atomic Lua script works cleanly (`ratelimit.py`), but team RPM is keyed per `key_id` while `team_user` can mint unlimited keys, and `is_blocked` is non-atomic (SEC-04). |
| **Exact & Semantic Caching (Redis + Neon `pgvector`)** | Partially implemented | Cross-team isolation, antonym/ID safeguards, and default `cache_semantic_enabled=False` verified (`cache.py`), but fallback responses cache under primary `model`, `semantic_cache` lacks HNSW/IVFFlat index & TTL reaper, and Redis hits undercount `hit_count`. |
| **Guardrails & Hindi/Hinglish PII Redaction** | Partially implemented | Devanagari/Hinglish + Indian ID redaction, blocked topics, and JSON schema repair pass unit tests (`guardrails.py`), but eval runs & `tool_calls[*].function.arguments` omit PII redaction (SEC-05). |
| **Prompt Registry & Evaluations** | Partially implemented | Versioned templates, `{{var}}` rendering, and cross-team eval read scoping pass unit tests (`prompts.py`), but `run_evaluation` accepts revoked API keys (SEC-02), skips PII redaction (SEC-05), and `get_prompt` vs `run_evaluation` disagree on global prompt visibility (SEC-11); `PromptsPage` hits `403` for `team_user` on global prompts. |
| **Control Plane Auth, Bootstrap & RBAC (`/api/auth/*`, `/admin/v1/*`)** | Partially implemented | Atomic `auth_bootstrap` singleton + scrypt + JWT `jti` work in code (`control_auth.py`), but `_check_jti_revoked` short-circuits on Redis miss and `_client_ip` trusts `X-Forwarded-For` (SEC-01, SEC-03). |
| **Provider Runtime Config Overrides (`PUT /admin/v1/providers/{p}`)** | Partially implemented | Persists to `provider_configs` and reloads active process (`providers.py`, `admin.py`), but does not propagate across multiple workers (SEC-13) and lacks SSRF metadata IP blocks (SEC-15). |
| **Observability, Traces & SQL Overview (`GET /admin/v1/overview`)** | Partially implemented | SQL aggregation & trace drawer work (`tracing.py`), but `TraceProcessor` drops `kind="telemetry"` events (`tracing.py:76-88`) and cache-hit queue is volatile in memory (SEC-14). |
| **A/B Routing & Shadow Traffic (`experiments.py`, `0009`)** | Partially implemented | A/B deterministic split & shadow comparison UI exist, but shadow calls bypass budgets/ledger/breakers (SEC-07), `ensure_tables()` drifts from `0009` + `promote_experiment` violates `ck_teams_policy_or_default` (SEC-09), and streaming A/B records zero cost/tokens on chunk 1. |
| **MCP Analytics Server (`POST /mcp` & stdio)** | Partially implemented | Tools (`top_spending_team`, etc.) work accurately, but `_authenticate_mcp` ignores `_check_jti_revoked` return value (SEC-01), `/mcp` is unthrottled (SEC-04), and malformed `params`/`sub` raise `500` (SEC-10). |
| **Reference Refund-Resolution Agent (`/admin/v1/refund-agent/*`)** | Partially implemented | Calls gateway exclusively via `ASGITransport`, binds `allowed_order_id`, and locks rows `FOR UPDATE` (`refund_agent.py`), but `refund_orders` lacks team ownership (SEC-06), `issue_refund` crashes on `"NaN"` & `escalate_ticket` skips policy checks (SEC-10), and `Reset Seed Orders` UI button shows to `team_user`. |
| **Frontend Control Console & `/sample-app`** | Implemented and verified (with minor UX/a11y bugs) | 16 routes wired cleanly to real APIs; `tsc --noEmit` & `7` Vitest tests pass; minor `team_user` 403 UI actions, accessibility & filter gaps remain. |
| **Deployment Live Endpoints (Render + Vercel + Neon + Upstash)** | Implemented and verified (health/auth only) | Live probe on `2026-12-26`: `/health/live`, `/health/ready` (`postgres: ok`, `redis: ok`), `/api/auth/status`, and Vercel root returned `200`; `/api/eval/providers` returned `404` (`TAP_EVAL_HOOKS_ENABLED=false`). |
| **Real-DB Load Benchmark (`50 concurrent` at 10x scale)** | Missing / Partially implemented | `scripts/load_test_streams.py` tests HTTP/SSE against in-memory fakes only; no benchmark exercises real Neon Postgres + Redis + multiple workers under load. |
| **Deployment & API Documentation Synchronization** | Partially implemented | Existing docs lag behind recent changes (`deployment.md` cites `0001–0008`, `architecture.md`/`testing.md` cite `0001–0007`, `api-contract.md` omits `/mcp`, `/experiments`, `/shadow`). |
| **Production TLS Integration Verification** | Blocked / Not independently verified | 2 TLS certificate rejection tests skip against local non-TLS `compose.test.yaml`; requires TLS-enabled Neon/Redis staging test target (without harming prod). |
