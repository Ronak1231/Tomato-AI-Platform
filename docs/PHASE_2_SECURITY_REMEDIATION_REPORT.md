# Tomato AI Platform — Phase 2 Security Remediation Report

**Date:** 2026-12-26  
**Baseline `HEAD`:** `e02948db6bc4cb949fddb6fe4fa7e069abcb9d2b` (`main`, layered atop Phase 1 working-tree changes)  
**Scope Executed:** Phase 1 Verification Gate follow-ups + **SEC-05** (PII protection across all paths) + **SEC-06** (refund agent team/customer authorization, concurrency & policy enforcement). Phase 3 items (`SEC-07`, `SEC-08`, `SEC-09`) were not modified.

---

## 1. Findings Remediated & Final Status

| Item | Severity | Final Status | Summary of Fix |
|---|---|---|---|
| **Phase 1 Follow-up 1 (Render/Cloudflare Client IP)** | Operational / P1 Hardening | **Fixed and regression-tested** | Updated `_parse_trusted_proxies` and `_client_ip` in [control_auth.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/control_auth.py) so `production` separates verified internal Render proxy peers (`_RENDER_PRIVATE_PROXY_CIDRS`) from trusted ingress CDN hops (`_CLOUDFLARE_EDGE_CIDRS`). Spoofed leftmost `X-Forwarded-For` values are skipped; real visitor IPs are preserved behind Cloudflare + Render. |
| **Phase 1 Follow-up 2 (Concurrent Key Cap Lock)** | Hardening / Concurrency | **Fixed and regression-tested** | Added `.with_for_update()` on the `teams` row inside `create_team_key` ([admin.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/admin.py)), serializing concurrent key creations in PostgreSQL so `max_active_keys_per_team` cannot be exceeded. |
| **Phase 1 Follow-up 3 (Pre-Auth `/mcp` IP Limit)** | Hardening | **Fixed and regression-tested** | Added pre-authentication IP sliding-window throttling (`mcp_ip:{ip}`, `Settings.mcp_ip_rpm=120`) at the entry of `mcp_http_endpoint` ([mcp_server.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/mcp_server.py)) before JWT/API-key verification. |
| **SEC-05 — Comprehensive PII Protection** | P1 / High | **Fixed and regression-tested** | Closed leakage paths across evaluations, multi-turn `tool_calls` JSON arguments, semantic cache persistence, structured logs, error validation responses, and `TraceProcessor`. |
| **SEC-06 — Refund Agent Authorization & Safety** | P1 / High | **Fixed and regression-tested** | Added `team_id` ownership + `refunded_amount_inr` balance tracking (`0010`), strict cross-team/customer checks, `NaN`/over-cap guards, policy-gated `escalate_ticket`, `<customer_message>` prompt delimiters, and atomic `FOR UPDATE` concurrency protection. |

*(Phase 3 P1 findings `SEC-07`, `SEC-08`, and `SEC-09` remain untouched and open for the next phase.)*

---

## 2. Exact Files Changed & Created

- **Phase 2 Modified Backend Files:**
  - [config.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/config.py) (`mcp_ip_rpm` setting)
  - [control_auth.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/control_auth.py) (`_CLOUDFLARE_EDGE_CIDRS`, `_parse_proxy_cidrs`, `_parse_trusted_proxies`, `_client_ip`)
  - [admin.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/admin.py) (`.with_for_update()` on `teams` in `create_team_key`)
  - [mcp_server.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/mcp_server.py) (pre-auth `mcp_ip_rpm` enforcement)
  - [guardrails.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/guardrails.py) (`_SECRET_RE`, `redact_value`, `_redact_any`, `_redact_json_or_text`, extended `redact_messages` covering nested `tool_calls[*].function.arguments`, `function_call.arguments`, `refusal`, `name`)
  - [prompts.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/prompts.py) (`create_dataset` input/expected redaction; `run_evaluation` `redact_messages` before provider calls + output/expected redaction before scoring/saving `eval_results`)
  - [chat.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/chat.py) (redacted repair assistant content, redacted error detail on `invalid_structured_output`, `pii_cache_bypass` if assistant response contains PII)
  - [cache.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/cache.py) (`HybridSemanticCache.store` & `MemorySemanticCache.store` scrub stored `prompt_text` and `response` JSON)
  - [errors.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/errors.py) (`_validation_error` runs `redact_pii`)
  - [logging.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/logging.py) (`_scrub_log_event` structlog processor)
  - [tracing.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/tracing.py) (`TraceProcessor.enqueue` scrubs dict `trace` payloads)
  - [refund_agent.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/refund_agent.py) (`team_id` + `refunded_amount_inr` schema, `_check_order_access`, `_evaluate_policy` balance checks, `[A-Z0-9_-]{3,64}` order ID validation, `req_amt.is_finite()` + `.quantize()`, atomic `UPDATE ... WHERE status NOT IN (...) AND refunded_amount_inr == 0`, `_evaluate_policy` gate on `escalate_ticket`, redacted `lookup_order` + `tool_trace`, delimited `<customer_message>`, team-scoped `list_refund_orders` / `create_mock_order` / `resolve_refund_endpoint`)
- **New Alembic Migration (Not Run Against Production):**
  - [0010_refund_orders_security.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/migrations/versions/0010_refund_orders_security.py) (adds nullable `team_id` FK + `ix_refund_orders_team_id` and `refunded_amount_inr` to `refund_orders`, with clean `downgrade()`)
- **New Tests & Updated Test Expectations:**
  - [test_security_phase2.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/tests/unit/test_security_phase2.py) *(new — 8 unit security regression tests)*
  - [test_security_phase2_stack.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/tests/integration/test_security_phase2_stack.py) *(new — 2 PostgreSQL + Redis concurrency & cache PII integration tests)*
  - [test_stack.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/tests/integration/test_stack.py) *(updated Alembic head assertion `"0009"` -> `"0010"`)*
- **Documentation:**
  - [FINAL_SECURITY_REMEDIATION_PLAN.md](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/docs/FINAL_SECURITY_REMEDIATION_PLAN.md) *(marked `SEC-05` & `SEC-06` Fixed and regression-tested)*
  - [PHASE_2_SECURITY_REMEDIATION_REPORT.md](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/docs/PHASE_2_SECURITY_REMEDIATION_REPORT.md) *(this report)*

---

## 3. Backup Locations

All files modified in Phase 2 (plus prior Phase 1 backups in `sec-phase1-pre/`) are preserved in [sec-phase2-pre/](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/sec-phase2-pre/):
- `sec-phase2-pre/admin.py`, `cache.py`, `chat.py`, `config.py`, `control_auth.py`, `errors.py`, `guardrails.py`, `logging.py`, `mcp_server.py`, `prompts.py`, `refund_agent.py`, `test_stack.py`, `FINAL_SECURITY_REMEDIATION_PLAN.md`

*(Note: `tracing.py` had not been modified in Phase 1 and was modified in Phase 2 by adding `redact_value` sanitization to `TraceProcessor.enqueue`; original pre-Phase-2 `tracing.py` matches `git show HEAD:backend/gateway/tracing.py`.)*

---

## 4. Verification & Integration Test Evidence

Executed cleanly after the final code edit against the isolated WSL2 Docker stack (`deploy/compose.test.yaml`: `pgvector/pgvector:pg16` + `redis:7-alpine`, torn down with `down -v` afterward):

| Gate (`.\scripts\check.ps1 -Integration`) | Result | Notes |
|---|---|---|
| `python -m ruff check .` | **Passed** | `0` lint warnings/errors |
| `python -m ruff format --check .` | **Passed** | `78 files already formatted` |
| `python -m mypy` | **Passed** | `Success: no issues found in 31 source files` |
| `python -m pytest -q` (Unit) | **484 passed, 47 deselected** | `+8` new Phase 2 security tests over Phase 1 (`476`), `0` regressions |
| `python -m pytest -q -m integration` | **45 passed, 2 skipped, 484 deselected** | `+2` live PG/Redis concurrency & cache PII tests, verifies `0001`–`0010` clean upgrade (`74.28s`) |
| Skipped Integration Details | 2 expected skips | `tests/integration/test_stack.py:72`: `postgres is not using TLS`, `redis is not using TLS` (throwaway containers run without TLS) |

---

## 5. Remaining Limitations & Open Phase 3 Scope

1. **Migration `0010` Not Yet Applied to Live Neon:** Existing live Neon databases will remain at `0009` until migration `0010_refund_orders_security.py` is explicitly approved and executed during deployment rollout.
2. **Global `SEED_ORDERS` Visibility (`team_id IS NULL`):** For backward compatibility with existing evaluator walkthroughs (`ORD-1001`–`ORD-1010`), `team_id IS NULL` synthetic demo rows remain visible to authenticated `team_user` accounts in `list_refund_orders`, while all tenant-created orders (`team_id != NULL`) are strictly isolated by `team_id`.
3. **Regex-Based PII Limits:** Heuristic Devanagari/Hinglish and numeric PII detectors (e.g., 12-digit Aadhaar patterns, named Hindi phrases) reduce accidental exposure substantially but cannot achieve 100% recall on arbitrary unstructured names/addresses without a contextual NER model.
4. **Open Phase 3 Findings (`SEC-07`, `SEC-08`, `SEC-09`) + P2/P3 Items:** Unmetered shadow traffic, `"block"` unpriced-primary bypass + `/v1/embeddings` lockout, and `experiments.py` `ensure_tables()` drift / `promote_experiment` constraint violation remain open awaiting Phase 3 approval.
