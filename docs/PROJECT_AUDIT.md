# Project audit (23 December 2026)

Based on reading the files. No project test suite, migration or provider call has been run.

## Implemented
- OpenAI-compatible chat completions, SSE streaming, tool calls
- OpenAI and Groq providers behind one registry
- Retry, fallback, circuit breaker (per process), deadline, client disconnect handling
- Team API keys (HMAC with pepper); CLI to create teams, revoke keys, deactivate teams
- Global cheapest, fastest and best routing; chaos header; evaluation hooks

## Partial
- M2: per-team routing written (migration 0003) but not run
- M2: with routing off and no fallback mapping, a chaos request can get 503
- Team rpm, budget and blocked topics are stored but not enforced
- Redis is used for readiness only

## Missing
GET /v1/models; control-plane API; users and roles; Anthropic, Gemini and a fifth provider;
rate limits; budgets; usage and cost records; semantic cache; guardrails; prompt registry;
evaluations; tracing; worker; frontend; refund agent; production deployment configuration.

GET /version was not verified in this pass.

## Tests
- Unit tests exist under backend/tests/unit; integration tests under backend/tests/integration
- Pass or fail: unknown, not run
- No test runs the SqlTeamStore queries against PostgreSQL

## Bugs and risks
- All work after M0 is uncommitted
- tomato-ai-platform.zip is in the project root; its contents were not inspected
- One provider's cooldown or open breaker affects every team
- The CLI accepts a default model that no provider lists
- No overall time limit on a stream after its first chunk
- README, architecture and API documents are partly stale

## Deployment blockers
Unverified tests and migrations; no rate limits or budgets; unauthenticated evaluation hooks
when enabled; no production configuration for Render or Vercel.
