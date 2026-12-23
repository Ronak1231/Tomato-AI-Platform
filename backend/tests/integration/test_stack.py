"""Runs against real PostgreSQL and Redis, configured through TAP_* settings."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import trustme
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from gateway.config import Settings, get_settings
from gateway.dependencies import create_engine
from gateway.main import create_app

pytestmark = pytest.mark.integration

ALEMBIC_INI = Path(__file__).parents[2] / "alembic.ini"


@pytest.fixture
def live_settings() -> Iterator[Settings]:
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


async def scalar(settings: Settings, query: str) -> object:
    engine = create_engine(settings)
    try:
        async with engine.connect() as connection:
            return await connection.scalar(text(query))
    finally:
        await engine.dispose()


def test_migration_is_repeatable_and_enables_pgvector(live_settings: Settings) -> None:
    import asyncio

    config = Config(str(ALEMBIC_INI))
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    assert asyncio.run(scalar(live_settings, "SELECT version_num FROM alembic_version")) == "0008"
    distance = asyncio.run(scalar(live_settings, "SELECT '[1,0]'::vector <=> '[0,1]'::vector"))
    assert distance == 1.0


def test_gateway_is_ready_with_real_dependencies(live_settings: Settings) -> None:
    with TestClient(create_app(live_settings)) as client:
        for _ in range(2):  # the second call reuses pooled connections
            response = client.get("/health/ready")
            assert response.status_code == 200, response.text
            assert response.json()["dependencies"] == {"postgres": "ok", "redis": "ok"}


def test_wrong_redis_password_is_reported(live_settings: Settings) -> None:
    broken = live_settings.model_copy(
        update={"redis_password": type(live_settings.redis_password)("wrong")}
    )
    with TestClient(create_app(broken)) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["dependencies"] == {"postgres": "ok", "redis": "unavailable"}


@pytest.mark.parametrize("name", ["postgres", "redis"])
def test_untrusted_certificate_is_rejected(
    live_settings: Settings, tmp_path: Path, name: str
) -> None:
    if not getattr(live_settings, f"use_{name}_tls"):
        pytest.skip(f"{name} is not using TLS")
    unrelated_ca = tmp_path / "unrelated-ca.pem"
    trustme.CA().cert_pem.write_to_path(str(unrelated_ca))
    broken = live_settings.model_copy(update={f"{name}_ca_file": unrelated_ca})
    with TestClient(create_app(broken)) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["dependencies"][name] == "unavailable"
