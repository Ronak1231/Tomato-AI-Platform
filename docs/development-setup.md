# Development setup (Windows, no Docker)

Requires Python 3.11 or newer (3.11.4 is the reference) and Git. Run every command from the
project root unless a step says otherwise.

## Install

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope Process Bypass
.\.venv\Scripts\Activate.ps1
cd backend
pip install -c requirements.lock -e ".[dev]"
cd ..
```

Unit tests, Ruff and mypy need no database, Redis or Docker: `.\scripts\check.ps1`

Integration tests run in GitHub Actions; see [testing](testing.md). No local database is needed.

## Hosted PostgreSQL and Redis

1. Create a Neon project for development only, separate from production, and an Upstash Redis
   database. Pick the same region for both, near where the gateway will run.
2. Create `.env` if you do not have one:

   ```powershell
   if (-not (Test-Path .env)) { Copy-Item .env.example .env }
   notepad .env
   ```

3. Fill in the values from each dashboard. Enter the parts separately, not a connection URL.

| Variable | Value |
|---|---|
| `TAP_POSTGRES_HOST` | Neon pooled host name (with `-pooler`) |
| `TAP_POSTGRES_USER` / `TAP_POSTGRES_PASSWORD` / `TAP_POSTGRES_DB` | Neon role, password, database |
| `TAP_POSTGRES_PORT` | Leave at 5432 |
| `TAP_REDIS_HOST` / `TAP_REDIS_PORT` | Upstash endpoint and port (TCP, not the REST URL) |
| `TAP_REDIS_USERNAME` | Upstash user, normally `default` |
| `TAP_REDIS_PASSWORD` | Upstash password |
| `TAP_DEPENDENCY_TIMEOUT_SECONDS` | 10, so that a sleeping database has time to wake |

4. Create the schema. Migrations use the direct host (without `-pooler`), and Alembic refuses a
   remote database unless this shell names that host. In a new PowerShell window:

   ```powershell
   .\.venv\Scripts\Activate.ps1
   $env:TAP_POSTGRES_HOST = Read-Host "Development DIRECT host"
   $env:TAP_ALLOW_REMOTE_MIGRATION = $env:TAP_POSTGRES_HOST
   alembic -c backend\alembic.ini upgrade head
   exit
   ```

5. Start the gateway:

   ```powershell
   uvicorn gateway.main:create_app --factory --reload --no-access-log
   ```

6. In a second window: `Invoke-RestMethod http://localhost:8000/health/ready`

Stop with Ctrl+C.

## Settings and TLS

- `.env` is always read from the project root. Environment variables override it.
- Hosts `localhost`, `127.0.0.1`, `::1`, `postgres` and `redis` default to plaintext. Every
  other host uses TLS with certificate and host name verification, which cannot be turned off.
- If a valid hosted certificate fails to verify on Windows, point `TAP_POSTGRES_CA_FILE` or
  `TAP_REDIS_CA_FILE` at the provider's CA bundle. Do not disable verification.

## Docker (optional)

Not required. This stack keeps a local database in a Docker volume.

`scripts\new-env.ps1` generates local passwords, then
`docker compose --env-file .env -f deploy/compose.yaml up -d --build --wait`.
Remove any hosted `TAP_*_HOST` settings first. Compose sets its own hosts.

## Layout

| Path | Contents |
|---|---|
| `backend/gateway/` | Gateway package |
| `backend/migrations/` | Alembic revisions |
| `backend/tests/unit`, `backend/tests/integration` | Gateway tests |
| `tests/` | Reserved for tests that span services |
| `deploy/` | Dockerfile and Compose file |

## Dependencies

`requirements.lock` pins the tested versions, including Windows-only `colorama`. After changing
`pyproject.toml`, install, run the checks and update the pins.

## Sequence for each milestone

Design, implement, unit test, integration test, document. One milestone at a time, reviewed
before the next begins.
