# Tomato AI Platform — Final Implementation Audit

**Date:** 2026-12-23
**Auditor:** Claude (independent review of the local project)
**Related:** [FINAL_SECURITY_REVIEW.md](FINAL_SECURITY_REVIEW.md)

## How this audit was done, and its limits

- **Method:** static reading of the local source, migrations, configuration and documents. The auditor had file access to the Windows machine but no shell on it.
- **Not run:** `check.ps1`, pytest (unit or integration), Ruff, mypy, npm lint/test/build, Playwright, migrations, the running application, any provider call, any deployment check, any dependency vulnerability scan.
- **One executed check:** the semantic-cache embedding logic was copied into a standalone script and run on Linux (section C, C3). It is a replica, not the project's test suite, and is not Windows verification.
- **Consequence:** no feature in this report is marked "Implemented and verified".
- **Not opened:** `.env`, `logs/m0-config.py`, `tomato-ai-platform.zip`, `m3-pre/`, `phase5b-pre/`.
- **Not read:** `ARCHITECTURE_DECISIONS.md`, `PROJECT_AUDIT.md`, `testing.md`, `development-setup.md`, several unit test files, `test_m1.py`, `test_routing_store.py`, `requirements.lock`, `alembic.ini`, `new-env.ps1`, `test-db-identity.sql`, `index.css`, `main.tsx`, `index.html`.
- **Changes made by this audit:** this file, an updated `FINAL_SECURITY_REVIEW.md`, and a copy of the previous security review saved as `FINAL_SECURITY_REVIEW.antigravity.md`. No code, migration or configuration was changed. No Git command was run.

---

## A. Executive summary

**Verdict: Not ready.**

The codebase is broad: a gateway with five provider adapters, retry/fallback/circuit breakers, a usage ledger, budgets, rate limiting, caching, guardrails, prompts and evaluations, a refund agent, a React console and deployment files. Several parts read as carefully built, notably the ledger, the reservation locking, the streaming cleanup and the migration guard.

Four defects block acceptance:

1. **JSON-schema repair fails against the real database.** The retry reuses attempt number 1, which violates a unique constraint. The client gets a 503 while the request is recorded as succeeded.
2. **Evaluation data is not isolated between teams.** Any signed-in user can list and read every team's evaluation runs and outputs.
3. **The semantic cache can return the answer to a different question.** It is on by default. "Cancel my subscription" and "Renew my subscription" under the same system prompt score 0.980, above the 0.92 threshold.
4. **Budgets fail open.** Models without a configured price cost nothing against an INR budget, and `render.yaml` configures no prices.

The earlier reports (`FINAL_PROJECT_AUDIT.md`, `FINAL_SECURITY_REVIEW.md`, `PROGRESS.md`) describe passing tests and working controls. Those claims were not reproduced here, and some are contradicted by the code.

### Repository state

Read from files under `.git`; no Git command was run.

- `refs/heads/main` and `refs/remotes/origin/main` both point to `fd56aa0946abdb9ee4c3061d527381c9ad2cc045`, which suggests the commit was pushed. The remote itself was not checked.
- The reflog shows two commits: `1026745` ("M0: Initialize project architecture") and `fd56aa0` ("Complete Tomato AI Platform (M1-M9 backend, React console, CI/CD, deployment)"), the latter dated about 15:07 IST on 23 December.
- `FINAL_PROJECT_AUDIT.md` describes a single commit with uncommitted work, so it is out of date.
- Uncommitted changes and commit contents could not be determined. Run `git status` and `git show --stat HEAD`, and confirm no secret or local archive was committed.

---

## B. Feature verification matrix

Statuses: **Unverified** = implemented but not verified; **Partial**; **Missing**; **Broken**.

### Gateway and providers

| Feature | Status | Note |
|---|---|---|
| OpenAI-compatible chat completions | Unverified | |
| Streaming | Unverified | Pre-first-chunk retry and fallback read as sound; no deadline after the first chunk (documented) |
| Tool calls | Unverified | |
| Error normalisation and request validation | Unverified | |
| Model selection and routing policy | Unverified | |
| Fallback, retries, timeouts, circuit breakers | Unverified | Breakers are per process |
| Embeddings endpoint | Broken | Returns hash vectors under any model name; no provider call |
| OpenAI, Groq adapters | Unverified | Never exercised against live APIs |
| Anthropic adapter | Partial | Uses Anthropic's OpenAI-compatibility layer (C11) |
| Gemini, Mistral adapters | Unverified | Mistral acceptance of `stream_options` unconfirmed |
| Token usage and attribution | Unverified | |

### Teams, usage, budgets, limits

| Feature | Status | Note |
|---|---|---|
| Teams and API keys | Partial | Rotate reactivates revoked keys (S-H4) |
| Control-plane login and roles | Partial | Isolation gaps (S-C1, S-H2) |
| Usage ledger (requests and attempts) | Unverified | |
| Price snapshots per attempt | Unverified | |
| Actual vs estimated cost | Partial | `estimated` is never written |
| INR budgets | Broken | Fail open (C4) |
| Token budgets | Partial | Unknown usage is not counted |
| Atomic reservation and settlement | Unverified | Row lock on the team reads as sound; concurrency not run |
| Crash recovery | Missing | No worker settles stuck requests or attempts |
| Per-key RPM | Partial | Bypassable by creating keys; fail-open by default |

### Cache, guardrails, observability

| Feature | Status | Note |
|---|---|---|
| Exact cache | Unverified | Two different redacted emails share a key (S-H5) |
| Semantic cache | Broken | Wrong answers (C3) |
| Cache TTL, team isolation, invalidation | Unverified | Expired rows are never deleted |
| Cache hit metrics | Partial | Redis exact hits do not increment `hit_count` |
| PII redaction | Partial | Gaps in S-H5 |
| Blocked topics, injection check | Unverified | Injection defaults to flag only |
| JSON-schema validation | Unverified | |
| JSON-schema repair | Broken | C1 |
| Traces, latency, error rate, spend by team | Unverified | Overview loads all rows into memory |
| Async worker (traces, aggregation, eval jobs, cache jobs) | Missing | `TraceProcessor` is only fed by tests |

### Prompts, evaluations, agent

| Feature | Status | Note |
|---|---|---|
| Prompt versions, publish, rollback | Partial | Publishing has no effect on any runtime call |
| Datasets | Unverified | |
| Eval execution | Partial | Synchronous; stays `running` on failure; bypasses budgets |
| Eval scoring | Broken | Substring match: expected "eligible" passes an answer of "ineligible" |
| Eval results and access control | Broken | S-C1 |
| Prompt v1 vs v2 comparison from the UI | Missing | UI cannot choose a prompt; no run detail view |
| Refund agent (calls via gateway only) | Partial | Uses the gateway; tool safety gaps (S-H3) |

### Console pages

No page was run in a browser.

| Page | Status | Note |
|---|---|---|
| Dashboard | Partial | "Gateway Online" badge is hard-coded |
| Teams and rate limits | Partial | Blank RPM/budget fields are ignored, so limits cannot be removed |
| Keys | Unverified | |
| Providers | Broken | Enable/Disable saves a row the gateway never reads, then reports success |
| Usage | Unverified | |
| Budgets | Partial | Claims threshold alerts that do not exist; "remaining" ignores reservations |
| Cache | Partial | No threshold setting |
| Guardrails | Partial | Events only, count capped at 50; no policy settings |
| Prompts | Unverified | |
| Evaluations | Partial | See above |
| Tracing | Unverified | |
| Settings | Unverified | Read-only |
| Pricing management | Missing | |
| User deactivation | Missing | |

---

## C. Backend findings

**C1 — Critical: schema repair violates a unique constraint.**
`chat.py` calls `executor.complete` a second time with the same `RequestRecorder`. `ResilientExecutor._run` restarts numbering at 1, and `usage_attempts` is unique on `(request_id, attempt_number)`. `RequestRecorder._require` turns the integrity error into `503 usage_store_unavailable`. The first attempt has already marked the request `succeeded` and released its reservation, so the ledger says success. The in-memory test ledger does not enforce uniqueness, which is why a unit test can pass. Fix: keep numbering on the recorder, delay request completion until validation finishes, and add an integration test.

**C2 — Critical: cross-team evaluation access.** See S-C1.

**C3 — Critical: semantic cache returns unrelated answers.**
The embedding in `cache.py` is 128-dimension feature hashing of words and character trigrams, not a semantic model. The semantic query filters by team and model only; it ignores `response_format`, sampling parameters and token limits, despite the module docstring. The only guard compares numbers and IDs. It applies to non-streaming, non-tool requests with temperature unset or ≤ 0.3.

| Pair (same literal IDs) | Similarity (threshold 0.92) |
|---|---|
| "Should I enable two factor authentication…" / "Should I not enable…" | 0.947 |
| "How do I enable automatic monthly payments…" / "…disable…" | 0.932 |
| Same system prompt: cold-pizza refund / delete my account | 0.932 |
| Same system prompt: "Cancel my subscription." / "Renew my subscription." | 0.980 |
| Same system prompt: opening hours / card charged twice | 0.941 |

Fix: turn semantic matching off by default; re-enable only with a real embedding model, separate matching of system prompt and parameters, and a test set of near-miss pairs. Raising the threshold alone is not enough.

**C4 — High: budgets fail open.**
- Unpriced models get `cost_inr = NULL` and an INR reservation of 0. `route_catalog` is empty by default and `render.yaml` does not set `TAP_ROUTE_CATALOG`.
- Timeouts and interrupted streams without usage record no cost, and the reservation is settled or released.
- The provider is not sent a `max_tokens` matching the reserved default of 4096, so actual output can exceed the reservation.

**C5 — High: evaluations and embeddings skip the gateway controls.** No ledger, budget, rate limit or guardrails. One eval request allows 200 items × 10 models × several versions.

**C6 — High: provider configuration is not applied.** `PUT /admin/v1/providers/{provider}` writes `provider_configs`, but `build_registry` reads only environment settings.

**C7 — Medium: no background processing.** `reap_expired_reservations` is only called by tests (expiry also happens when the same team next reserves). Requests can stay `in_progress` and attempts `dispatched` after a crash.

**C8 — Medium: published prompts are not consumable.** No API resolves a published version; `prompt_id` is never set on usage. An eval with `prompt_id` and no versions runs every version.

**C9 — Medium: evaluation robustness.** Runs execute inside the HTTP request; an unexpected failure leaves status `running`; scoring passes on substring or 70% word overlap.

**C10 — Medium: control-plane queries** have no timeout or database error handling, and the overview loads all request rows.

**C11 — Medium: Anthropic compatibility layer.** Anthropic's documentation says the OpenAI-compatibility layer is meant for testing and comparison rather than long-term production, and `response_format` and `seed` support is limited. Documentation versions differ on exact `response_format` behaviour, so test it live. Sources: <https://platform.claude.com/docs/en/api/openai-sdk>, <https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk>.

**C12 — Low:** CLI `--default-provider` accepts only `openai` and `groq`; the refund agent's chaos list likewise.

**C13 — Low:** `/v1/chat/completions` returns 200 from cache without a budget check (cost is zero).

---

## D. Frontend findings

Read from source only; no lint, type check, build, test or browser run.

1. Provider Enable/Disable is nonfunctional (C6).
2. "Gateway Online" is hard-coded.
3. Blank limit fields are silently ignored on team edit; the API treats null as "no change".
4. The Budgets page claims threshold alerts; only `expired` and `exceeded` events are written.
5. Evaluations cannot select a prompt or show per-item results.
6. No controls for pricing, injection mode, PII toggle, cache threshold or user deactivation.
7. Guardrail event count is capped at 50.
8. If `VITE_API_BASE_URL` is unset on Vercel, API calls hit the SPA rewrite.
9. Only two frontend tests exist.
10. No server secret was found in frontend source. The built `dist/` bundle was not inspected.
11. Responsive layout, console errors and accessibility are unverified.

---

## E. Database findings

- Migrations `0001`–`0007` form a linear chain and define downgrades. None was executed here.
- No approximate-nearest-neighbour index on the pgvector column.
- The `0004` downgrade destroys usage history.
- Expired semantic-cache rows are never deleted.
- The code has no separation between migration and runtime database roles.
- Only a connect timeout is set; no statement timeout.
- `asyncpg` behaviour through Neon's pooled (PgBouncer) endpoint is unverified.
- Neon cold starts can exceed the 2 s default dependency timeout; `render.yaml` sets 10 s.
- The unique attempt constraint is correct; the caller is wrong (C1).

---

## F. Security findings

Details and fixes are in [FINAL_SECURITY_REVIEW.md](FINAL_SECURITY_REVIEW.md).

| Severity | Findings |
|---|---|
| Critical | S-C1 cross-team evaluation access; S-C2 first visitor can claim admin on a fresh public deployment |
| High | S-H1 unmetered evals and embeddings; S-H2 team users can change and publish global prompts; S-H3 refund agent tool safety; S-H4 key rotation and creation bypass revoke and RPM; S-H5 PII redaction gaps and shared cache keys; S-H6 budgets fail open |
| Medium | S-M1 no login throttling; S-M2 logout does not revoke, 24 h tokens; S-M3 rate limit fails open; S-M4 injection flag-only and output guardrails skipped on streams; S-M5 eval hooks create unlimited teams when enabled; S-M6 JWT secret derived from the key pepper if unset |
| Low | S-L1 provider base URLs visible to team users; S-L2 broad Aadhaar pattern; S-L3 base image not pinned by digest; S-L4 password hashing blocks the event loop |

---

## G. Testing results

### Actually run

| Check | Result |
|---|---|
| Standalone replica of the cache embedding (Linux, `python3 -I`) | 5 of 5 near-miss pairs matched above 0.92 (table in C3) |

### Not run (no shell on the Windows machine)

| Check | Command |
|---|---|
| Ruff, format check, mypy, unit tests | `.\scripts\check.ps1` (Python 3.11) |
| Frontend lint, tests, type check and build | in `frontend`: `npm run lint`, `npm test`, `npm run build` |
| Integration tests | start `deploy\compose.test.yaml`, set the variables used in `.github/workflows/ci.yml`, then `.\scripts\check.ps1 -Integration` |
| Browser tests | no Playwright suite was found |
| Real product flow (team → key → call → usage → trace → budget) | manual |

`check.ps1` runs `ruff check`, `ruff format --check`, `mypy` and `pytest -q`; it does not rewrite files. Integration tests are deselected by default, so a passing run does not mean they ran. The integration fixtures refuse anything but the disposable stack on `127.0.0.1:55432` and `56379`. Never point them at Neon.

### Unverified claims

`PROGRESS.md` reports 443 passed, 39 deselected, 2 frontend tests passed, and Ruff and mypy clean. None of this was reproduced. The 39 deselected tests are not evidence of anything until run. Whether GitHub Actions has run is unknown.

---

## H. Deployment readiness

| Target | Status | Gaps |
|---|---|---|
| Neon | Configuration prepared | Migrations not run here; pooled vs direct, pgvector and roles unverified |
| Render | Configuration prepared | No migration step; no `TAP_ROUTE_CATALOG`, routing, default or fallback variables; no admin bootstrap variables |
| Vercel | Configuration prepared | Root Directory must be `frontend`; `VITE_API_BASE_URL` must be set |
| Redis | Configuration prepared | Remote hosts require TLS, so Render's internal non-TLS Key Value will not work |
| GitHub | Configuration prepared | CI has unit, frontend and integration jobs; no run result was checked |

In production, an empty `TAP_CORS_ORIGINS` means no CORS middleware, so the console cannot call the API cross-origin. No deployment evidence exists for any target.

---

## I. Required corrections, in priority order

**Do before any deployment**

1. Critical bugs: fix schema repair (C1); disable semantic matching by default (C3).
2. Security: team checks on eval run, list and detail, including dataset and prompt ownership (S-C1); require a bootstrap secret or environment-provided admin (S-C2); admin-only changes to global prompts (S-H2); meter or restrict evals and embeddings (S-H1); bind refund tools to the requested order, enforce the policy cap, lock the row and block status regressions (S-H3); refuse rotation of revoked keys and limit keys or apply RPM per team (S-H4).
3. Data integrity: refuse or estimate unpriced and unknown-usage calls, write `estimated` costs, send `max_tokens` (C4); add a job that settles stuck requests and reservations (C7).

**Do before claiming the features**

4. Broken core: apply provider configuration or remove the control (C6); make published prompts callable (C8); replace eval scoring (C9); implement or remove embeddings.
5. Missing: async worker; prompt-version comparison and run detail in the console; pricing and guardrail settings; redaction of tool arguments, embeddings and eval input.
6. UI and performance: console findings D2–D4 and D7; aggregate the overview in SQL; database timeouts; vector index if semantic caching returns; load test (50 streams, p95 gateway overhead under 50 ms is a stated goal).
7. Documentation: correct the earlier reports; add the performance measurements the requirements ask for in the README.

Every fix in 1–3 needs a test against disposable PostgreSQL and Redis, because the in-memory fakes miss database constraints.

No fix has been implemented. Implementation awaits your authorization.

---

## J. Final verdict

**Not ready.**

Evidence: a required guardrail path that cannot succeed against the real schema (C1), cross-team data exposure (S-C1), a default-on cache that matches unrelated questions (C3, measured) and budgets that do not bind for unpriced models (C4). In addition, no test, build or live flow was verified by this audit, and there is no deployment evidence.

To reach "Ready for staging": correct priorities 1–3, pass `check.ps1`, the frontend checks and the integration suite, and complete one real end-to-end flow against a non-production database.
