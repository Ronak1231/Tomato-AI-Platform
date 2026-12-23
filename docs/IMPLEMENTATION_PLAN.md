# Implementation plan

The mandatory competition milestones in requirements.md come first. Wider scope (five
providers, users and roles, marketing page, animation libraries) follows them.

1. Stabilize: run checks, commit a baseline, run integration tests on the disposable stack
2. M2: per-team routing (migration 0003), chaos fallback configuration, store tests
3. Control plane: admin authentication, teams, keys (issue and rotate), GET /v1/models
4. M3: usage ledger from provider token counts, then rate limits and budgets
5. M7: traces and the worker
6. M5: guardrails. It comes before the cache so that cached data is already redacted
7. M4: semantic cache
8. M6: prompt registry and evaluations
9. Frontend
10. M8: refund agent
11. Remaining providers, deployment, documentation
