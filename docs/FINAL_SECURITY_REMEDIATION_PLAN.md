# Tomato AI Platform — Final Security Remediation Plan

**Date:** 2026-12-26  
**Basis:** Static code audit of `backend/gateway/*`, `backend/migrations/versions/*`, and `frontend/src/*` (`HEAD`: `e02948d`).  
**Note:** Every finding below is verified directly against current source code; earlier Phase 1/Phase 2 remediations that already hold are excluded from open defects and noted under "Existing Protection."

---

## Summary of Confirmed Open Vulnerabilities & Integrity Defects

| ID | Priority | Severity | Status | Area | Target File(s) & Function(s) |
|---|---|---|---|---|---|
| **SEC-01** | P1 | High | **Fixed and regression-tested** | JWT Revocation (`POST /mcp` + Redis short-circuit + fail-closed) | `mcp_server.py:_authenticate_mcp`, `control_auth.py:_check_jti_revoked` |
| **SEC-02** | P1 | High | **Fixed and regression-tested** | Revoked Key Bypass in Evaluation Runs | `prompts.py:run_evaluation` |
| **SEC-03** | P1 | High | **Fixed and regression-tested** | Auth Lockout & Bootstrap Rate-Limit Bypass via `X-Forwarded-For` | `control_auth.py:_client_ip`, `_parse_trusted_proxies`, `login`, `bootstrap` |
| **SEC-04** | P1 | High | **Fixed and regression-tested** | Team RPM Multiplication via Key Creation + Unthrottled `/mcp` | `ratelimit.py:enforce_rate_limit`, `enforce_named_rate_limit`, `is_blocked`, `admin.py:create_team_key`, `mcp_server.py:mcp_http_endpoint` |
| **SEC-05** | P1 | High | **Fixed and regression-tested** | Unredacted PII in Eval Path, `tool_calls` Args, Logs, Errors, Traces & Cache | `guardrails.py:redact_messages`, `redact_value`, `prompts.py`, `chat.py`, `cache.py`, `errors.py`, `logging.py`, `tracing.py` |
| **SEC-06** | P1 | High | **Fixed and regression-tested** | Global `refund_orders` Ownership, Customer Authz, Over-Refund & `NaN` / Escalation Safety | `refund_agent.py`, `migrations/versions/0010_refund_orders_security.py` |
| **SEC-07** | P1 | High | Not fixed *(Phase 2+)* | Shadow Traffic Unmetered, Unbudgeted & Un-breakered | `experiments.py:execute_shadow_call`, `chat.py` |
| **SEC-08** | P1 | High | Not fixed *(Phase 2+)* | `unpriced_model_policy="block"` Primary Bypass & Embeddings Lockout | `chat.py`, `providers.py:create_embeddings`, `config.py` |
| **SEC-09** | P1 | High | Not fixed *(Phase 2+)* | Alembic `0009` vs `ensure_tables()` Drift & `promote_experiment` Constraint Crash | `experiments.py:ensure_tables`, `upsert_shadow_policy`, `promote_experiment`, `0009` |
| **SEC-10** | P2 | Medium | Not fixed *(Phase 2+)* | Refund Agent `NaN` 500 & Unguarded `escalate_ticket` + MCP Input Type Errors | `refund_agent.py:execute_refund_tool`, `mcp_server.py:handle_mcp_payload`, `_authenticate_mcp` |
| **SEC-11** | P2 | Medium | Not fixed *(Phase 2+)* | Prompt Read/Run Mismatch & Cross-Tenant Global Slug Squatting | `prompts.py:get_prompt`, `run_evaluation`, `create_prompt` |
| **SEC-12** | P2 | Medium | Not fixed *(Phase 2+)* | Fallback Cached Under Primary Model + Schema Repair Double-Spend/Telemetry Skew | `chat.py`, `usage.py:RequestRecorder.begin` |
| **SEC-13** | P2 | Medium | Not fixed *(Phase 2+)* | Multi-Worker State Divergence (`providers`, `CircuitBreakers`, `MemoryRateLimiter`) | `providers.py`, `resilience.py`, `ratelimit.py` |
| **SEC-14** | P2 | Medium | Not fixed *(Phase 2+)* | `TraceProcessor` Drops `"telemetry"` Events & Volatile Cache-Hit Queue | `tracing.py:_process_event`, `chat.py` |
| **SEC-15** | P3 | Low | Not fixed *(Phase 2+)* | SSRF Link-Local/Metadata Gaps, CORS `*`, Missing Security Headers & JWT Secret Fallback | `config.py`, `main.py`, `control_auth.py:_jwt_secret`, `errors.py` |

*(No P0 unauthenticated remote exploit or hardcoded secret exposure was found in the audited tree.)*

---

## Detailed Remediation Matrix

### SEC-01 (P1 / High) — **Fixed and regression-tested (Phase 1)** — MCP Ignores JWT Revocation & Redis Miss Skips DB Revocation
- **Location:** `backend/gateway/mcp_server.py:_authenticate_mcp`; `backend/gateway/control_auth.py:_check_jti_revoked`.
- **Phase 1 Fix Implemented:** `_authenticate_mcp` now checks `if await _check_jti_revoked(request, payload.get("jti")): raise ApiError(401, "token_revoked", ...)`. `_check_jti_revoked` returns `True` immediately on positive Redis hit (avoiding extra DB queries), queries `_user_store(request).is_token_revoked(jti)` on Redis `None` or error, fails closed (`return True`) when `jti` is missing/malformed, and raises `503 revocation_check_unavailable` if the revocation store fails.
- **Test Evidence:** `test_sec01_mcp_and_control_plane_enforce_jwt_revocation`, `test_sec01_revocation_check_fails_closed_when_stores_unavailable` in `backend/tests/unit/test_security_phase1.py`.

### SEC-02 (P1 / High) — **Fixed and regression-tested (Phase 1)** — Revoked Team API Key Used by `POST /admin/v1/evaluations/runs`
- **Location:** `backend/gateway/prompts.py:run_evaluation`.
- **Phase 1 Fix Implemented:** Filtered `api_keys` query with `api_keys.c.team_id == eval_team_id, api_keys.c.is_active.is_(True)` ordered by `api_keys.c.created_at.desc()`, and enforced `if key_row is None or not bool(key_row["is_active"]): raise ApiError(403, "active_team_key_required", ...)`. Role and `resolve_team_scope` ownership checks remain enforced.
- **Test Evidence:** `test_sec02_evaluation_requires_active_team_api_key_and_rejects_revoked` in `backend/tests/unit/test_security_phase1.py`.

### SEC-03 (P1 / High) — **Fixed and regression-tested (Phase 1)** — `X-Forwarded-For` Spoofing Bypasses Login Lockout & Bootstrap Throttling
- **Location:** `backend/gateway/control_auth.py:_client_ip`, `_parse_trusted_proxies`, `_is_trusted_proxy`; `backend/gateway/config.py:Settings.trusted_proxies`.
- **Phase 1 Fix Implemented:** `_client_ip` now ignores `X-Forwarded-For` unless `request.client.host` matches `TAP_TRUSTED_PROXIES` (or Render private/CGNAT/loopback CIDRs in `production` when `TAP_TRUSTED_PROXIES` is unset). For trusted proxy peers, `X-Forwarded-For` is walked right-to-left skipping trusted proxy hops so leftmost spoofed headers are ignored.
- **Test Evidence:** `test_sec03_client_ip_trusted_proxy_right_to_left_and_direct_spoof_resistance`, `test_sec03_spoofed_xff_cannot_bypass_login_lockout_or_bootstrap_throttling` in `backend/tests/unit/test_security_phase1.py`; `test_login_bruteforce_protection_and_logout_token_revocation` in `backend/tests/unit/test_phase2_hardening.py`.

### SEC-04 (P1 / High) — **Fixed and regression-tested (Phase 1)** — Team RPM Multiplication via Key Creation & Unthrottled `/mcp`
- **Location:** `backend/gateway/ratelimit.py:enforce_rate_limit`, `enforce_named_rate_limit`, `RedisRateLimiter.is_blocked`, `MemoryRateLimiter`; `backend/gateway/admin.py:create_team_key`; `backend/gateway/mcp_server.py:mcp_http_endpoint`; `backend/gateway/config.py:max_active_keys_per_team`, `mcp_rpm`.
- **Phase 1 Fix Implemented:** `enforce_rate_limit` now checks shared `team:{team_id}` (or `{scope}:team:{team_id}`) alongside `key:{key_id}` so extra API keys cannot multiply team RPM across workers. `create_team_key` rejects inactive teams (`403`), caps active keys per team (`max_active_keys_per_team=20`, `429`), and throttles key creation per team. `mcp_http_endpoint` now enforces `enforce_named_rate_limit` (`mcp:team:{team_id}` / `mcp:actor:{actor}`, `degraded_local`), and `RedisRateLimiter.is_blocked` uses atomic `_IS_BLOCKED_LUA` honoring `fail_mode="closed"` (`503`).
- **Test Evidence:** `test_sec04_multiple_team_keys_cannot_multiply_rpm_and_workers_share_redis_quota`, `test_sec04_create_team_key_enforces_active_key_cap`, `test_sec04_mcp_endpoint_enforces_rate_limit_for_jwt_and_api_key`, `test_sec04_is_blocked_respects_fail_mode_closed` in `backend/tests/unit/test_security_phase1.py`.

### SEC-05 (P1 / High) — **Fixed and regression-tested (Phase 2)** — PII Leakage Across Evaluations, `tool_calls`, Logs, Errors, Traces & Cache
- **Location:** `backend/gateway/guardrails.py:redact_messages`, `redact_value`, `_redact_json_or_text`; `backend/gateway/prompts.py:create_dataset`, `run_evaluation`; `backend/gateway/chat.py`; `backend/gateway/cache.py`; `backend/gateway/errors.py`; `backend/gateway/logging.py:_scrub_log_event`; `backend/gateway/tracing.py:TraceProcessor.enqueue`.
- **Phase 2 Fix Implemented:**
  - Extended `redact_pii` to mask provider/gateway secret keys (`tap_...`, `sk-...`, `gsk_...`, `AIza...`) and extended `redact_messages` + `redact_value` to recursively scrub nested JSON inside `tool_calls[*].function.arguments`, `function_call.arguments`, `refusal`, `name`, and `content`.
  - Redacted PII in `create_dataset`, `run_evaluation` (rendered prompts, provider completion `output_text`, and stored `expected_text`), JSON validation repair messages and error details (`chat.py`, `errors.py:_validation_error`), structlog output (`_scrub_log_event`), `TraceProcessor.enqueue`, and `HybridSemanticCache`/`MemorySemanticCache.store` (plus pre-store response PII cache bypass with `pii_cache_bypass` audit event in `chat.py`).
- **Test Evidence:** `test_sec05_nested_tool_arguments_and_multiturn_pii_redacted_before_provider`, `test_sec05_provider_errors_logs_traces_and_semantic_cache_scrub_pii`, `test_sec05_eval_dataset_and_run_cross_team_and_pii_redaction` in `backend/tests/unit/test_security_phase2.py`; `test_concurrent_refund_and_cache_pii_redaction_in_postgres_redis` in `backend/tests/integration/test_security_phase2_stack.py`.

### SEC-06 (P1 / High) — **Fixed and regression-tested (Phase 2)** — Refund Orders Ownership, Customer Authz, Duplicate/Over-Refund & Concurrency Safety
- **Location:** `backend/gateway/refund_agent.py:refund_orders`, `_evaluate_policy`, `_check_order_access`, `execute_refund_tool`, `run_refund_agent`, `list_refund_orders`, `create_mock_order`, `resolve_refund_endpoint`; `backend/migrations/versions/0010_refund_orders_security.py`.
- **Phase 2 Fix Implemented:**
  - Added migration `0010` (`team_id` FK on `refund_orders` with `ix_refund_orders_team_id`, plus `refunded_amount_inr` balance column).
  - Scoped `create_mock_order` and `list_refund_orders` via `resolve_team_scope` so team users can only create/view their own team's orders (and non-PII global seed demos), blocking cross-team order enumeration and mutations (`403`).
  - Enforced server-side `_check_order_access` (team ownership + optional `customer_email` verification) before invoking `/v1/chat/completions` in `run_refund_agent` and inside `execute_refund_tool`, validated `[A-Z0-9_-]{3,64}` order IDs, replaced LLM `customer_name` exposure in `lookup_order` with `[CUSTOMER_REDACTED]`, isolated `<customer_message>` with untrusted-data delimiters, rejected non-finite/`NaN`/over-cap/`> remaining_balance` refunds, gated `escalate_ticket` by `_evaluate_policy`, and guarded `UPDATE refund_orders` atomically against duplicate concurrent refunds with `FOR UPDATE` + status/balance predicates.
- **Test Evidence:** `test_sec06_refund_agent_team_customer_ownership_overrefund_concurrency`, `test_sec06_refund_endpoints_enforce_team_order_isolation_and_customer_match` in `backend/tests/unit/test_security_phase2.py`; `test_concurrent_refund_and_cache_pii_redaction_in_postgres_redis` in `backend/tests/integration/test_security_phase2_stack.py`.

### SEC-07 (P1 / High) — Shadow LLM Traffic Unmetered, Unbudgeted & Un-breakered
- **Location:** `backend/gateway/experiments.py:execute_shadow_call` (`lines 922-984`), `backend/gateway/chat.py` (`lines 610-638`).
- **Finding:** Spawns unbounded `asyncio.create_task` calling `candidate_provider.complete` directly without `RequestRecorder`, `reserve_budget`, or `CircuitBreakers`.
- **Impact:** Exhausted or zero-budget teams can trigger real unbilled LLM spend and overwhelm the worker or provider without breaker protection.
- **Existing Protection:** `sample_rate_pct` gate, `provider_timeout_seconds` timeout, PII-redacted preview storage (`_safe_preview`).
- **Minimal Safe Fix:** Bound shadow tasks with an `asyncio.Semaphore`, check team budget availability / record `UsageLedger` attempt + settlement for shadow runs, and pass through `CircuitBreakers`.
- **Regression Test:** Team with exhausted budget does not fire outbound shadow completion; shadow spend is recorded in `usage_attempts`/`budget_events`.

### SEC-08 (P1 / High) — `unpriced_model_policy="block"` Primary Bypass & Embeddings Lockout
- **Location:** `backend/gateway/chat.py` (`lines 404-413`), `backend/gateway/providers.py:create_embeddings` (`lines 333-341`), `backend/gateway/config.py:route_catalog_must_use_known_names` (`lines 199-207`).
- **Finding:** `chat.py:407` uses `not any(price_for(...) is not None ...)`, allowing an unpriced primary candidate whenever a fallback is priced (`max_candidate_cost_inr` skips `None`). Conversely, `create_embeddings` checks `price_for(settings, "local", ...)` when `Settings` forbids `"local"` in `route_catalog`.
- **Impact:** Budgeted teams bypass spend caps on unpriced primaries under `"block"`; `/v1/embeddings` always fails with `400` under `"block"`.
- **Existing Protection:** Default `"estimate"` policy applies fallback pricing (`500`/`1500` INR/MTok).
- **Minimal Safe Fix:** Filter or reject unpriced candidates whenever `unpriced_model_policy == "block"` (`all(price_for(...) is not None ...)`), and support a configurable embedding rate/exemption for `"local"` embeddings.
- **Regression Test:** Budgeted team with `"block"` policy calling unpriced primary + priced fallback is rejected (`400`) or skips unpriced primary; `/v1/embeddings` succeeds or bills configured local rate.

### SEC-09 (P1 / High) — Alembic `0009` vs `ensure_tables()` Drift & `promote_experiment` Crash
- **Location:** `backend/gateway/experiments.py` (`lines 31-118, 492-512, 661-686, 769-829`), `backend/migrations/versions/0009_shadow_and_ab_routing.py`.
- **Finding:** `ensure_tables()` runs `create_all` using table metadata lacking `0009`'s check constraints & indexes (`ck_ab_pct`, `ix_ab_experiments_team_active`, `ix_ab_observations_exp_variant`, `ck_shadow_pct`, `ix_shadow_results_team_created`), causing `0009`'s `has_table()` guards to skip them. `shadow_policies.team_id` `unique=True` allows multiple `NULL` global policies. `promote_experiment` updates `default_provider`/`default_model` without clearing `routing_policy=None`, violating `ck_teams_policy_or_default`.
- **Minimal Safe Fix:** Remove runtime `create_all()` (fail clearly on `UndefinedTableError` until Alembic runs), add partial unique index `WHERE team_id IS NULL` + atomic `INSERT ... ON CONFLICT` for `shadow_policies`, and set `routing_policy=None` in `promote_experiment`.
- **Regression Test:** Integration test running `promote_experiment` on a team with `routing_policy="cheapest"`, plus concurrent global `upsert_shadow_policy` keeping 1 row.

---

### P2 (Medium) & P3 (Low) Fixes

- **SEC-10 (P2):** In `refund_agent.py:351`, validate `req_amt.is_finite()` and `.quantize(Decimal("0.01"))`; in `escalate_ticket` (`lines 388-396`), verify order eligibility for escalation (`status == "refund_requested"` / non-empty `reason`). In `mcp_server.py:425`, verify `isinstance(params, dict)` (returning `-32602`) and wrap `uuid.UUID(str(payload["sub"]))` (`line 492`) in `try/(KeyError, ValueError)` returning `401`.
- **SEC-11 (P2):** Align `prompts.py:get_prompt` and `run_evaluation` on global prompt visibility (either allow read-only `get_prompt` for global prompts OR block `team_user` from running global prompts), and scope `prompts.slug` uniqueness per `(team_id, slug)` (plus partial unique index `WHERE team_id IS NULL`) instead of global uniqueness. Also add an explicit `team_id` column to `eval_runs`.
- **SEC-12 (P2):** Skip `cache.store` when fallback occurred (`recorder.final_model != model`); reserve conservatively when schema repair is possible and avoid setting `fallback_used=True` or overwriting `"redacted"` trace `guardrail_action` on same-provider schema repair retries.
- **SEC-13 (P2):** Broaden multi-worker synchronization for `PUT /admin/v1/providers/{p}` (Redis pub/sub or DB version check) and bound/TTL `MemoryRateLimiter._windows`; consider `pool_pre_ping=True` in `dependencies.py`.
- **SEC-14 (P2):** Remove dead `kind="telemetry"` queue writes or handle them in `TraceProcessor._process_event`, and fix `PrimedStream._settle_record()` to record accurate streaming A/B metrics (tokens, cost, status) after stream completion.
- **SEC-15 (P3):** Block link-local/metadata/unspecified IPs (`169.254.0.0/16`, `0.0.0.0`, `fe80::/10`) in `remote_providers_require_https`; reject `cors_origins` containing `*` with `allow_credentials=True`; require explicit `TAP_ADMIN_JWT_SECRET` in `production` (no derivation from `api_key_pepper`); add `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Cache-Control: no-store` on `/api/auth/*` and `/admin/v1/*`.
- **Frontend RBAC/A11y Cleanups:** Hide `Reset Seed Orders` (`RefundAgentPage`) and global experiment `Promote`/`Stop` buttons (`ExperimentsPage`) for `team_user`, sync `PromptsPage` with SEC-11, and add keyboard/dialog semantics to clickable table rows and `TracingPage` drawer.

---

## Recommended Implementation Order

1. **Batch 1 (Auth & Tenant Isolation P1s):** SEC-01 (`mcp_server.py`, `control_auth.py`), SEC-02 (`prompts.py`), SEC-03 (`control_auth.py`), SEC-04 (`ratelimit.py`, `admin.py`, `mcp_server.py`).
2. **Batch 2 (PII, Refund Ownership & Crash Hardening):** SEC-05 (`guardrails.py`, `prompts.py`), SEC-06 + SEC-10 (`refund_agent.py`, `mcp_server.py`), SEC-11 (`prompts.py`).
3. **Batch 3 (Billing, Shadow & Schema Integrity):** SEC-08 (`chat.py`, `providers.py`), SEC-09 (`experiments.py` + Alembic `0010`), SEC-07 (`experiments.py`), SEC-12 (`chat.py`, `usage.py`).
4. **Batch 4 (Observability, Multi-Worker & Headers):** SEC-13, SEC-14, SEC-15 + frontend RBAC/a11y polish, followed by full unit + Docker integration verification before deploy.
