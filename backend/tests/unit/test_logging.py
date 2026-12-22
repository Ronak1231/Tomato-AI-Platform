import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway.logging import RequestContextMiddleware, configure_logging


def make_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.get("/ok")
    async def ok() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("kaboom")

    return app


def test_valid_request_id_is_echoed() -> None:
    response = TestClient(make_app()).get("/ok", headers={"X-Request-ID": "abc-123"})
    assert response.headers["X-Request-ID"] == "abc-123"


@pytest.mark.parametrize("bad", ["has space", "x" * 129, 'quote"d'])
def test_unsafe_request_id_is_replaced(bad: str) -> None:
    response = TestClient(make_app()).get("/ok", headers={"X-Request-ID": bad})
    assert response.headers["X-Request-ID"] != bad
    assert len(response.headers["X-Request-ID"]) == 32


def test_log_is_json_without_query_or_headers(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    TestClient(make_app()).get(
        "/ok?api_key=sk-secret", headers={"Authorization": "Bearer sk-secret"}
    )
    output = capsys.readouterr().out
    assert "sk-secret" not in output
    records = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    done = next(r for r in records if r["event"] == "request_completed")
    assert done["path"] == "/ok" and done["status"] == 200 and done["request_id"]


def test_unhandled_error_returns_safe_json() -> None:
    response = TestClient(make_app()).get("/boom")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]
    assert "kaboom" not in response.text
