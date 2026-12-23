# Testing

## Commands

```powershell
# Backend lint, format check, mypy, and unit tests
.\scripts\check.ps1

# Backend including PostgreSQL + Redis integration tests (requires disposable stack)
.\scripts\check.ps1 -Integration

# Frontend typecheck, Vitest component/integration tests, and production build
cd frontend
npm run lint
npm test
npm run build
```

## Coverage

| Suite | Dependencies | What is verified |
|---|---|---|
| Backend Unit (`backend/tests/unit/`) | None (in-memory fakes & `httpx2.MockTransport`) | Settings, `.env`, TLS, auth/RBAC, 5-provider routing, fallback, breakers, SSE streaming, disconnects, usage ledger, INR/token budgets, sliding-window rate limits, PII redaction, blocked topics, prompt injection, JSON schema repair, semantic cache isolation, prompt rendering, percentiles, refund agent, E2E flow |
| Backend Integration (`backend/tests/integration/`) | Disposable PostgreSQL 16 + pgvector & Redis (`deploy/compose.test.yaml`) | Migrations `0001`–`0007` upgrade/downgrade, pgvector extension, readiness, TLS error handling, `SqlTeamStore` routing constraints, `SqlUsageLedger` concurrency & reservation expiry |
| Frontend (`frontend/src/test/`) | JSDOM + mocked `fetch` | Admin bootstrap validation, login, real overview metrics rendering, team navigation, expired session 401 handling |

## Integration Test Safety

Integration tests refuse to run unless `TAP_TEST_DISPOSABLE=1` and the database matches `127.0.0.1:55432`, database `tap_test`, role `tap_test_runner`, and the `tap_identity.stack` marker from `deploy/test-db-identity.sql`. They run automatically on GitHub Actions (`.github/workflows/ci.yml`). Never run integration tests against Neon.
