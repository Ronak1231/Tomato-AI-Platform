# Deployment

| Part | Target | Config |
|---|---|---|
| Gateway & Control API | Render Web Service (Docker) | `render.yaml`, `deploy/gateway.Dockerfile` |
| Enterprise Console | Vercel (Vite React SPA) | `frontend/vercel.json`, `frontend/.env.example` |
| PostgreSQL + pgvector | Neon (separate dev & prod projects) | Pooled (`-pooler`) for runtime, direct for Alembic |
| Managed Redis | Upstash / Redis Cloud (TLS) | Sliding-window RPM & exact cache |

---

## 1. Neon PostgreSQL Setup

1. Create separate **development** and **production** Neon projects in the same region as Render and Redis.
2. Enable `pgvector` (handled automatically by migration `0001_enable_pgvector.py`).
3. Create an application runtime role (read/write DML on tables, no DDL) and keep the owner role for migrations.
4. Apply Alembic migrations (`0001` through `0007`) against the **direct** (non-`-pooler`) Neon host from a clean PowerShell session:

```powershell
.\.venv\Scripts\Activate.ps1
$env:TAP_POSTGRES_HOST = Read-Host "Neon DIRECT host"
$env:TAP_POSTGRES_USER = Read-Host "Migration role"
$env:TAP_POSTGRES_DB = Read-Host "Database"
$secret = Read-Host "Password" -AsSecureString
$env:TAP_POSTGRES_PASSWORD = [System.Net.NetworkCredential]::new("", $secret).Password
$env:TAP_ALLOW_REMOTE_MIGRATION = $env:TAP_POSTGRES_HOST
alembic -c backend\alembic.ini upgrade head
```

---

## 2. Managed Redis Setup (Upstash / Redis Cloud)

Provision a TLS-enabled Redis instance in the same region and configure:
- `TAP_REDIS_HOST`
- `TAP_REDIS_PORT` (typically `6379`)
- `TAP_REDIS_USERNAME` (e.g. `default`)
- `TAP_REDIS_PASSWORD`

Remote hosts automatically enforce TLS with certificate & hostname verification.

---

## 3. Render Backend Deployment

1. Connect the GitHub repository in Render using `render.yaml` (or create a Docker Web Service with Dockerfile `./deploy/gateway.Dockerfile` and build context `./backend`).
2. Render injects `$PORT`; `deploy/gateway.Dockerfile` binds `0.0.0.0:${PORT:-8000}`.
3. Health check path: `/health/live` (avoids waking Neon unnecessarily on liveness probes; use `/health/ready` for dependency checks).
4. Set required secrets in Render Environment Variables (never commit `.env`):
   - `TAP_ENVIRONMENT=production`
   - `TAP_DEPENDENCY_TIMEOUT_SECONDS=10`
   - `TAP_POSTGRES_HOST` (Neon `-pooler` host), `TAP_POSTGRES_USER`, `TAP_POSTGRES_PASSWORD`, `TAP_POSTGRES_DB`
   - `TAP_REDIS_HOST`, `TAP_REDIS_PORT`, `TAP_REDIS_USERNAME`, `TAP_REDIS_PASSWORD`
   - `TAP_API_KEY_PEPPER` (≥ 32 random chars)
   - `TAP_ADMIN_JWT_SECRET` (≥ 32 random chars)
   - `TAP_CORS_ORIGINS=https://<your-app>.vercel.app`
   - Provider API keys and model lists (`TAP_OPENAI_*`, `TAP_GROQ_*`, `TAP_ANTHROPIC_*`, `TAP_GEMINI_*`, `TAP_MISTRAL_*`)

---

## 4. Vercel Frontend Deployment

1. Import the GitHub repository in Vercel with Root Directory set to `frontend`.
2. Build command: `npm run build`, Output directory: `dist` (configured in `frontend/vercel.json` with SPA rewrite).
3. Add environment variable:
   - `VITE_API_BASE_URL=https://<your-render-service>.onrender.com`
4. Never place database credentials, Redis passwords, peppers, or LLM provider keys in `VITE_*` variables.

---

## 5. Post-Deploy Verification Checklist

1. `GET https://<render-host>/health/live` returns `200 {"status":"ok"}`.
2. `GET https://<render-host>/health/ready` returns `200 {"status":"ok","dependencies":{"postgres":"ok","redis":"ok"}}`.
3. Open `https://<vercel-host>/`, bootstrap or sign in as administrator, create a team, issue an API key, send a `/v1/chat/completions` request, and confirm traces, usage, and INR spend appear in the Overview and Request Traces pages.
