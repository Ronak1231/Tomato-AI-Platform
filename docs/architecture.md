# Architecture

The competition requirements (M1-M8, G1-G3) are not yet recorded in this repository. Everything
below marked "planned" is provisional until it has been checked against them.

## Services

| Service | Responsibility | Status |
|---|---|---|
| gateway | Request path: authentication, limits, routing, streaming | M0: health only |
| migrate | One-off database migration job | M0 |
| postgres (pgvector) | Durable data and vectors | M0 |
| redis | Short-lived counters and cache | M0 |
| control API | Keys, configuration, usage queries | Planned |
| worker | Usage rollups, embeddings, evaluations | Planned |
| dashboard (`frontend/`) | Operator UI | Planned |

The control API is separate from the gateway so that management traffic and its permissions
stay off the request path. A service gets a folder only when it has code.

```
clients -> gateway -> LLM providers
             |  \
          Redis  PostgreSQL + pgvector <- control API <- dashboard
                        ^
                      worker
```

## Technology

| Choice | Reason |
|---|---|
| Python, FastAPI | Async I/O suits a proxy that mostly waits on providers |
| pydantic-settings | Validated configuration; secrets masked in output |
| SQLAlchemy 2, asyncpg, Alembic | Async database access with versioned schema |
| Redis | Shared state across gateway instances |
| pgvector | Vector search without running another database |
| structlog | One JSON object per log line |

## Database

M0 creates only the `vector` extension. Planned tables, each added by the module that uses it:
`tenants`, `api_keys` (hashes only), `providers`, `models`, `routes`, `request_log`,
`usage_rollups`, `budgets`, `semantic_cache`, `audit_log`.

## API

| Endpoint | Purpose |
|---|---|
| `GET /health/live` | Process is running; checks no dependencies |
| `GET /health/ready` | 200 if PostgreSQL and Redis answer, otherwise 503 |
| `GET /version` | Service name and version |

Every response carries `X-Request-ID`. A safe incoming value is kept; otherwise one is made.
Unhandled errors return `{"error": {"code": "internal_error", "request_id": "..."}}`.
`/docs` and `/openapi.json` are disabled when `TAP_ENVIRONMENT=production`.

Planned: OpenAI-compatible `/v1/chat/completions`, `/v1/models`, `/v1/embeddings` on the
gateway, and `/admin/v1/*` on the control API.

## Security rules

- Secrets come from the environment; `.env` is ignored by Git.
- Logs never include headers, query strings or bodies.
- HTTP client loggers are limited to warnings because URLs can contain keys.
- Compose publishes ports on `127.0.0.1` only.
- M0 has no authentication. Do not expose it to a network.
