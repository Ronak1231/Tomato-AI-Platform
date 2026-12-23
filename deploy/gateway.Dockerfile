FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml requirements.lock ./
COPY gateway ./gateway
RUN pip install -c requirements.lock .
COPY alembic.ini ./
COPY migrations ./migrations

RUN useradd --system --uid 10001 app
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --retries=5 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health/live', timeout=4)"]
CMD ["sh", "-c", "uvicorn gateway.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --no-access-log"]
