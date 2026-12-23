# Phase 1 Remediation Report — Tomato AI Platform

**Date:** 2026-12-23  
**Scope:** Authorized code-level remediation following `docs/INDIA_AI_OPEN_ROUND2_REQUIREMENTS_AUDIT.md`, `docs/FINAL_IMPLEMENTATION_AUDIT.md`, and `docs/FINAL_SECURITY_REVIEW.md`.  
**Rules Observed:** No `.env` opened or printed; no secrets committed; no `git add`/`commit`/`push`; no database migrations modified; no production deployment executed.

---

## 1. Remediated Findings

### 1. Schema Repair & Usage Ledger (`attempt_number` Collision)
- **Original finding:** On JSON Schema repair retry, `chat.py` called `ResilientExecutor.complete()` a second time using the same `RequestRecorder`. `ResilientExecutor._run()` reset `total = 0`, assigning `attempt_number = 1` again (`uq_usage_attempts_number` violation on PostgreSQL -> `503 usage_store_unavailable`) while attempt 1 had already marked `usage_requests.status = 'succeeded'`.
- **Root cause:** `RequestRecorder.begin()` trusted the caller's loop counter `number` instead of allocating a monotonic attempt counter, and `ResilientExecutor.complete()` unconditionally finalized the request after attempt 1.
- **Files changed:** `backend/gateway/usage.py`, `backend/gateway/execution.py`, `backend/gateway/chat.py`, `backend/tests/unit/fakes.py`, `backend/tests/unit/test_remediation.py`, `backend/tests/integration/test_usage_store.py`.
- **Fix implemented:**
  - `RequestRecorder.begin()` now maintains a monotonic `self._attempt_count += 1` across retries and repair passes, and `add_attempt_totals()` aggregates tokens and cost across attempts on the request trace.
  - `ResilientExecutor.complete()` and `AttemptHandle.succeeded()` accept `finalize_request: bool = True`; `chat.py` passes `finalize_request=False` when `response_format` validation is active and calls `await recorder.finish("succeeded")` only after schema validation passes.
  - `MemoryLedger.reserve_attempt()` now enforces `(request_id, attempt_number)` uniqueness so unit tests catch collisions just like PostgreSQL.
- **Tests added:**
  - Unit: `test_schema_repair_allocates_unique_attempt_numbers_and_finalizes_request_status`, `test_schema_repair_failure_and_exhaustion_marks_request_failed`, `test_schema_repair_provider_error_during_retry_marks_failed` (`test_remediation.py`).
  - Integration: `test_schema_repair_sequential_attempts_succeed_under_postgres_unique_constraint` (`test_usage_store.py`).

### 2. Evaluation Authorization & Team Isolation
- **Original finding:** `GET /admin/v1/evaluations/runs`, `GET /admin/v1/evaluations/runs/{run_id}`, and `POST /admin/v1/evaluations/runs` allowed cross-team reads/executions of other teams' datasets, prompts, model outputs, and results.
- **Root cause:** Missing `resolve_team_scope` and dataset/prompt ownership checks in `prompts.py`.
- **Files changed:** `backend/gateway/prompts.py`, `backend/tests/unit/test_remediation.py`.
- **Fix implemented:**
  - `list_eval_runs` joins `eval_datasets` and `users` and filters to the authenticated `team_user`'s team.
  - `get_eval_run` checks dataset ownership (and creator team when dataset is global) via `user.team_id`, raising `403` on cross-team access.
  - `run_evaluation` validates `resolve_team_scope` on both `dataset["team_id"]` and `prompt["team_id"]`.
  - `create_dataset` rejects mismatched `body.team_id` for `team_user`s.
- **Tests added:** `test_cross_team_prompt_and_eval_authorization` (`test_remediation.py`).

### 3. Admin Bootstrap Security
- **Original finding:** Fresh deployments allowed any unauthenticated public visitor calling `POST /api/auth/bootstrap` to register as `admin` without a secret, and concurrent requests were not serialized in-process.
- **Root cause:** `bootstrap()` checked only `count_users() == 0` with no server-side bootstrap token.
- **Files changed:** `backend/gateway/config.py`, `backend/gateway/control_auth.py`, `frontend/src/context/AuthContext.tsx`, `frontend/src/pages/LoginPage.tsx`, `frontend/src/test/app.test.tsx`, `.env.example`, `backend/tests/unit/test_remediation.py`, `backend/tests/unit/test_control_plane_and_agent.py`, `backend/tests/unit/test_e2e_flow.py`.
- **Fix implemented:**
  - Added `TAP_ADMIN_BOOTSTRAP_TOKEN` (`SecretStr | None`, min 16 chars) in `Settings`.
  - `POST /api/auth/bootstrap` rejects requests (`403 bootstrap_disabled`) unless `TAP_ADMIN_BOOTSTRAP_TOKEN` is configured and matches in constant time (`hmac.compare_digest`), serialized under `_BOOTSTRAP_LOCK`. Repeated calls still return `409 already_bootstrapped`.
  - Updated `GET /api/auth/status` (`bootstrap_enabled`) and `LoginPage.tsx` to require the initialization token when enabled or instruct operators to configure server credentials when disabled.
- **Tests added:** `test_admin_bootstrap_requires_token_and_prevents_repeated_or_privileged_abuse` (`test_remediation.py`) and updated frontend `app.test.tsx`.

### 4. Prompt Registry Authorization
- **Original finding:** `team_user` accounts could add versions to or publish global (`team_id=None`) prompts; metadata edit lacked explicit role checks.
- **Root cause:** `if prompt["team_id"] is not None:` skipped checks when `team_id` was `None`.
- **Files changed:** `backend/gateway/prompts.py`, `backend/tests/unit/test_remediation.py`.
- **Fix implemented:** Added `_require_prompt_write_access(user, prompt_team_id)` requiring `user.role == "admin"` for global prompts (`team_id=None`) and `resolve_team_scope` for team-owned prompts across `create_prompt`, `update_prompt_metadata` (`PATCH /admin/v1/prompts/{id}`), `create_prompt_version`, and `publish_prompt_version`.
- **Tests added:** Covered in `test_cross_team_prompt_and_eval_authorization` (`test_remediation.py`).

### 5. Semantic Cache Correctness & Safety Defaults
- **Original finding:** Semantic matching was enabled by default (`cache_enabled=True`) using feature-hash vectors without system-prompt/parameter isolation or negation/antonym intent guards, causing false-positive hits on opposite requests.
- **Root cause:** `HybridSemanticCache.lookup` queried by `(team_id, model)` only without `request_hash` context isolation or intent compatibility checks, and semantic mode lacked its own opt-in flag.
- **Files changed:** `backend/gateway/config.py`, `backend/gateway/cache.py`, `backend/gateway/chat.py`, `.env.example`, `backend/tests/unit/test_guardrails_cache_providers.py`, `backend/tests/unit/test_remediation.py`.
- **Fix implemented:**
  - Added `cache_semantic_enabled: bool = False` (`TAP_CACHE_SEMANTIC_ENABLED=false` by default) so only exact caching runs unless semantic matching is explicitly opted in.
  - Added `build_context_hash(messages, params)` hashing system/developer prompts, `response_format`, `temperature`, `top_p`, `max_completion_tokens`, `stop`, and `seed`, stored in `semantic_cache.request_hash` and filtered during semantic lookup.
  - Added `_intent_compatible()` rejecting negation mismatches (`not`, `no`, `never`, `don't`, etc.) and opposing action verb pairs (`cancel`/`renew`, `delete`/`create`, `refund`/`pay`/`payment`/`another`, `enable`/`disable`, etc.).
  - Excluded dynamic/personalized requests (`body.user is not None` or PII-redacted prompts) from cache read/write so two requests differing only in redacted PII cannot collide.
- **Tests added:** `test_semantic_cache_disabled_by_default_and_blocks_opposites_and_context_mismatch` (`test_remediation.py`).

### 6. Budget Enforcement & Unknown-Pricing Policy
- **Original finding:** Unpriced models returned `cost_inr = None` and INR reservation `0`, bypassing `budget_inr` limits, and `spent_inr == budget_inr` allowed execution (`>` instead of `>=`). Also `max_completion_tokens` was not propagated to the provider when defaulting to `4096`.
- **Root cause:** `price_for` had no fallback pricing policy and `reserve_budget` checked only strict `>`.
- **Files changed:** `backend/gateway/config.py`, `backend/gateway/usage.py`, `backend/gateway/chat.py`, `.env.example`, `backend/tests/unit/test_remediation.py`.
- **Fix implemented:**
  - Added explicit `unpriced_model_policy: Literal["estimate", "block"] = "estimate"` with configurable fallback rates (`unpriced_fallback_input_inr_per_mtok=500`, `unpriced_fallback_output_inr_per_mtok=1500`).
  - Under `"block"`, budgeted teams calling unpriced models receive `400 unpriced_model_not_allowed`. Under `"estimate"`, `reserve_budget` reserves conservative fallback INR cost and `AttemptRecorder` writes `cost_basis="estimated"`.
  - Tightened `reserve_budget` boundary to reject when `spent_inr + active_inr >= budget_inr` (and likewise for `token_budget`).
  - Propagates `max_completion_tokens = output_limit` to the provider when reserving budget.
- **Tests added:** `test_budget_blocks_unpriced_models_and_exhausted_boundary` (`test_remediation.py`).

### 7. Trace Processor Integration
- **Original finding:** `TraceProcessor` was instantiated in `main.py` lifespan, but never called by `chat.py` and had no ledger persistence handler.
- **Files changed:** `backend/gateway/tracing.py`, `backend/gateway/main.py`, `backend/gateway/chat.py`, `backend/tests/unit/test_remediation.py`.
- **Fix implemented:**
  - Wired `TraceProcessor(ledger=ledger)` in `main.py`.
  - Cache-hit traces (`kind="cache_hit"`) now enqueue asynchronously onto `trace_processor` instead of blocking the response on two Postgres writes; provider-path completions/failures also enqueue telemetry events.
  - Added `failed_count` error handling and `flush()` / graceful drain on shutdown.
- **Tests added:** `test_trace_processor_persists_cache_hits_and_handles_failures` (`test_remediation.py`).

### 8. Refund Agent Security & Key Rotation Hardening
- **Original finding:** `execute_refund_tool` did not bind `order_id` to the requested order, did not lock rows (`FOR UPDATE`), did not enforce partial-refund caps, and allowed `escalate_ticket` to overwrite `refunded` orders. `/resolve` did not verify the caller owned the supplied `team_api_key`, `/reset` allowed non-admins, and `rotate_team_key` could reactivate revoked keys.
- **Files changed:** `backend/gateway/refund_agent.py`, `backend/gateway/admin.py`, `backend/tests/unit/test_remediation.py`, `backend/tests/unit/test_control_plane_and_agent.py`.
- **Fix implemented:**
  - Bound `allowed_order_id=target_order_id` across tool execution, enforced `_evaluate_policy` Decimal caps (including partial refund cap), added `FOR UPDATE` row locking, and blocked transitions out of `refunded`/`escalated`.
  - `/admin/v1/refund-agent/resolve` verifies the `team_api_key` belongs to the caller's team (unless admin); `/reset` requires `require_admin`.
  - `rotate_team_key` in `admin.py` now rejects rotating an already revoked key (`400 key_revoked`).
- **Tests added:** `test_refund_tool_blocks_order_id_injection_partial_overcap_and_double_refund` and `test_refund_agent_endpoint_blocks_other_team_api_key_and_non_admin_reset` (`test_remediation.py`).

### 9. Gemini Backup Configuration Documentation
- **Files changed:** `docs/deployment.md`.
- **Status:** Documented exact setup and secret-free verification steps for `TAP_GEMINI_API_KEY`, `TAP_GEMINI_MODELS`, and `TAP_FALLBACK_MODELS`. Runtime `.env` currently has only `groq` registered (`gemini_key_set: False`, `gemini_models: ""`, `fallback_configured: False`).

---

## 2. Actual Test Results (Post-Remediation)

- **Backend (`.\scripts\check.ps1`):**
  - `ruff check .`: passed
  - `ruff format --check .`: 66 files already formatted
  - `mypy`: Success: no issues found in 29 source files
  - `pytest -q`: **453 passed**, **40 deselected** (`@pytest.mark.integration` deselected locally; no Docker/Postgres/Redis on host)
- **Frontend (`frontend/`):**
  - `npm run lint` (`tsc --noEmit`): passed
  - `npm test` (Vitest): **2 passed** (`src/test/app.test.tsx`)
  - `npm run build`: succeeded (`dist/` built)

---

## 3. Remaining Open Risks & Items Not Fixed in Phase 1

1. **Integration & live DB verification:** 40 integration tests (`test_stack.py`, `test_routing_store.py`, `test_usage_store.py`) have not executed locally because Docker/Postgres/Redis are not running on this Windows host.
2. **Gemini backup not yet configured in `.env` / Render:** Live Groq -> Gemini failover cannot be claimed until you add `TAP_GEMINI_API_KEY`, `TAP_GEMINI_MODELS`, and `TAP_FALLBACK_MODELS` in your secret settings and test it.
3. **Unmetered `/admin/v1/evaluations/runs` & `/v1/embeddings`:** Evaluation runs execute synchronously against providers inside the HTTP request and do not debit team INR budgets; `/v1/embeddings` uses deterministic 128-dim feature hashing rather than calling an upstream embeddings model.
4. **Provider config UI override (`PUT /admin/v1/providers/{provider}`):** Persists to `provider_configs`, while `build_registry` builds clients from `TAP_*` environment variables at startup.
5. **Other residual security items:** Login endpoint has no brute-force lockout; logout is client-side (24h JWT lifetime); Redis rate limiter defaults to `fail_mode="open"`; `GET /admin/v1/overview` aggregates request rows in Python rather than SQL; `reap_expired_reservations` runs opportunistically on next reservation rather than on a periodic timer.
6. **Regression risk:** Clients previously relying on zero-arg `/api/auth/bootstrap` or default-on semantic matching must now pass `TAP_ADMIN_BOOTSTRAP_TOKEN` (or use `TAP_ADMIN_BOOTSTRAP_EMAIL`/`PASSWORD`) and opt into `TAP_CACHE_SEMANTIC_ENABLED=true`.
