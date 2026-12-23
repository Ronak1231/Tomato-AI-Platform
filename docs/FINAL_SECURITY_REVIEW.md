# Final Security Review — Tomato AI Platform

**Review date:** 2026-12-23
**Status:** Not acceptable for a public deployment until the Critical and High findings are fixed.
**Method:** static source review only. Nothing was executed against the application, no dependency scan was done, and `.env` was not opened. The previous version of this document is kept as `FINAL_SECURITY_REVIEW.antigravity.md`.
**Full audit:** [FINAL_IMPLEMENTATION_AUDIT.md](FINAL_IMPLEMENTATION_AUDIT.md)

## Critical

**S-C1 — Evaluation data crosses team boundaries.** `GET /admin/v1/evaluations/runs` and `/runs/{run_id}` return all runs, inputs' expected answers and model outputs to any signed-in user. `POST /runs` checks neither dataset nor prompt ownership, so a team user can run another team's dataset or prompt by ID. (`gateway/prompts.py`)
*Fix:* scope every query by team, record the owning team on each run, add negative tests with two teams.

**S-C2 — Open admin bootstrap.** `POST /api/auth/bootstrap` lets the first caller create the administrator. `render.yaml` defines no `TAP_ADMIN_BOOTSTRAP_*` variables, and concurrent calls may race.
*Fix:* require a one-time secret or create the admin from the environment or CLI; make creation atomic.

## High

**S-H1 — Unmetered provider spend.** Evaluation runs and `/v1/embeddings` bypass budgets, the ledger, rate limits and guardrails. Any team user can start runs of up to 200 items × 10 models × several versions.

**S-H2 — Team users can alter global prompts.** For prompts with no team, the add-version and publish routes perform no role check.

**S-H3 — Refund agent trusts the model.** The model supplies `order_id`, unbound to the requested order, so injected text can act on other orders. `issue_refund` enforces the ₹2,000 cap and 14-day window but not the partial-refund cap. `escalate_ticket` can overwrite `refunded`, allowing a second refund. Rows are not locked. Any user can run or reset the demo.

**S-H4 — Key controls can be bypassed.** Team users can create unlimited keys, each with its own RPM window. Rotating a revoked key creates a new active key, undoing an administrator's revocation.

**S-H5 — PII protection gaps.** Tool-call arguments, embeddings input and evaluation input are not redacted. Two requests that differ only in an email address redact to the same text and share a cached answer within a team.

**S-H6 — Budgets fail open.** Unpriced models and calls with unknown usage accrue no cost. See C4 in the audit.

## Medium

- **S-M1:** no login rate limit or lockout.
- **S-M2:** logout does not revoke tokens; lifetime is 24 hours; the token sits in `sessionStorage`.
- **S-M3:** the Redis rate limit fails open by default; `/v1/embeddings`, `/v1/models` and `/v1/usage` are not limited.
- **S-M4:** prompt injection is flag-only by default; output checks cover JSON schema only and are skipped for streams.
- **S-M5:** `/api/eval/team` is unauthenticated when enabled and creates teams with no RPM or budget by default. It is off by default; production needs a second flag and limits creation to 10 per minute per process.
- **S-M6:** if the admin JWT secret is unset, it is derived from the API-key pepper.

## Low

- **S-L1:** provider base URLs are visible to team users (API keys are not returned).
- **S-L2:** the Aadhaar pattern redacts any 12-digit number.
- **S-L3:** the container base image is not pinned by digest.
- **S-L4:** synchronous password verification blocks the event loop.

## Controls that read as sound (not tested)

- API keys stored as HMAC-SHA256 with a pepper and compared in constant time; plaintext shown only at creation or rotation.
- Passwords hashed with salted scrypt.
- Database access uses bound parameters.
- Request body size limit and strict request models.
- TLS required for remote PostgreSQL and Redis; HTTPS required for remote providers.
- Logs omit headers and bodies; provider errors are not echoed.
- Alembic is blocked against remote hosts without an explicit shell variable.
- Container runs as non-root.
- No server secret found in frontend source.

## Corrections to the previous review

| Earlier statement | What the code shows |
|---|---|
| Team users cannot view other teams | Evaluation routes expose other teams' data (S-C1) |
| Semantic cache partitioned by `response_format` and messages | Only the exact path is; the semantic path filters team and model |
| JSON-schema validation with one repair retry is tested | The test uses a fake ledger; the real schema rejects the retry |
| `issue_refund` enforces server-side INR caps | Not the partial-refund cap, and the order is not bound (S-H3) |

## Not assessed

Dependency vulnerabilities, live penetration testing, deployed headers and CORS, database role permissions, Redis server configuration, the built frontend bundle, and Git history for committed secrets.

## Residual risk

Heuristic injection detection cannot stop all attacks. Tool actions must be authorised server-side regardless of model output.
