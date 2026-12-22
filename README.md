# Tomato AI Platform

A multi-service LLM gateway. Current milestone: **M0, project foundation**. It serves health
and version endpoints only; no LLM features yet.

## Quick start (Windows PowerShell, Docker Desktop)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\new-env.ps1
docker compose --env-file .env -f deploy/compose.yaml up -d --build --wait
Invoke-RestMethod http://localhost:8000/health/ready
```

If port 5432, 6379 or 8000 is taken, set `TAP_POSTGRES_PORT`, `TAP_REDIS_PORT` or
`TAP_GATEWAY_PORT` in `.env`.

Stop with `docker compose --env-file .env -f deploy/compose.yaml down`. Adding `-v` also
deletes the database. PostgreSQL keeps the password it was first created with, so if you
replace `.env` you must also delete that volume.

## Documentation

- [Architecture](docs/architecture.md)
- [Development and testing](docs/development.md)
