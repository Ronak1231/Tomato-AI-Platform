# Development and testing

## Setup (PowerShell, Python 3.12 or newer)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
cd backend
pip install -c requirements.lock -e ".[dev]"
cd ..
powershell -ExecutionPolicy Bypass -File scripts\new-env.ps1
```

## Checks

```powershell
powershell -ExecutionPolicy Bypass -File scripts\check.ps1
```

This runs Ruff, mypy and the unit tests, which need no services. For integration tests:

```powershell
docker compose --env-file .env -f deploy/compose.yaml up -d --wait postgres redis
powershell -ExecutionPolicy Bypass -File scripts\check.ps1 -Integration
```

Integration tests run migrations against the configured database, so use a development one.
If you changed ports in `.env`, the tests pick them up.

## Run the gateway without its container

From `backend/`, with PostgreSQL and Redis running:

```powershell
alembic upgrade head
uvicorn gateway.main:create_app --factory --reload --no-access-log
```

## Layout

| Path | Contents |
|---|---|
| `backend/gateway/` | Gateway package |
| `backend/migrations/` | Alembic revisions |
| `backend/tests/unit`, `backend/tests/integration` | Gateway tests |
| `tests/` | Reserved for tests that span services |
| `deploy/` | Dockerfile and Compose file |

## Sequence for each module

Design, implement, unit test, integration test, document. One milestone at a time, reviewed
before the next begins.

## Dependencies

`requirements.lock` pins the versions that were tested. It was generated on Linux. After
changing dependencies in `pyproject.toml`, install them and regenerate it.
