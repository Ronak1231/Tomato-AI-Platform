import asyncio

from fastapi.testclient import TestClient

from gateway.config import Settings
from gateway.main import create_app


async def up() -> None:
    return None


async def down() -> None:
    raise ConnectionError("secret-host refused")


async def hangs() -> None:
    await asyncio.sleep(10)


def get_ready(settings: Settings, **checks):  # type: ignore[no-untyped-def]
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.checks = checks
        return client.get("/health/ready")


def test_ready_when_all_dependencies_answer(settings: Settings) -> None:
    response = get_ready(settings, postgres=up, redis=up)
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "dependencies": {"postgres": "ok", "redis": "ok"}}


def test_unavailable_when_one_fails_without_leaking_detail(settings: Settings) -> None:
    response = get_ready(settings, postgres=down, redis=up)
    assert response.status_code == 503
    assert response.json()["dependencies"] == {"postgres": "unavailable", "redis": "ok"}
    assert "secret-host" not in response.text


def test_hanging_dependency_times_out(settings: Settings) -> None:
    assert get_ready(settings, redis=hangs).status_code == 503


def test_liveness_and_version(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        assert client.get("/health/live").json() == {"status": "ok"}
        assert client.get("/version").json() == {"name": "tomato-gateway", "version": "0.1.0"}


def test_api_docs_are_off_in_production(settings: Settings) -> None:
    production = settings.model_copy(update={"environment": "production"})
    with TestClient(create_app(production)) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
