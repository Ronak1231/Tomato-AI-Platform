"""Body limit, provider URLs, key usage writes, eval hooks and the migration environment."""

import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_m1 import chat, gateway, make_settings

from gateway.evaluation import PRODUCTION_TEAMS_PER_MINUTE

ROOT = Path(__file__).resolve().parents[3]
JSON_TYPE = {"Content-Type": "application/json"}


@pytest.mark.parametrize("chunked", [False, True])
def test_oversized_body_is_413_before_authentication(chunked: bool) -> None:
    data = b"x" * 2000
    content = iter([data[:1000], data[1000:]]) if chunked else data
    with gateway(max_request_body_bytes=1024) as (client, _, seen):
        response = client.post("/v1/chat/completions", content=content, headers=JSON_TYPE)
    assert response.status_code == 413 and not seen
    assert response.json()["error"]["code"] == "request_too_large"
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


def test_body_within_the_limit_is_served() -> None:
    with gateway(max_request_body_bytes=1024) as (client, store, _):
        assert chat(client, store.add()).status_code == 200


@pytest.mark.parametrize("field", ["openai_base_url", "groq_base_url"])
def test_remote_provider_urls_need_https(field: str) -> None:
    with pytest.raises(ValidationError) as error:
        make_settings(**{field: "http://api.example.com/v1"})
    assert "unit-test-only" not in str(error.value)
    make_settings(**{field: "http://127.0.0.1:9000/v1"})


def test_failed_key_usage_write_does_not_reject_the_request() -> None:
    async def fail(key_id: uuid.UUID) -> None:
        raise OSError("read-only database")

    with gateway() as (client, store, _):
        key = store.add()
        store.touch_key = fail  # type: ignore[method-assign]
        assert chat(client, key).status_code == 200


def test_eval_hooks_in_production_need_an_opt_in() -> None:
    with pytest.raises(ValidationError):
        make_settings(environment="production", eval_hooks_enabled=True)


def test_eval_team_creation_is_limited_in_production() -> None:
    settings = {
        "environment": "production",
        "eval_hooks_enabled": True,
        "eval_hooks_allow_production": True,
    }
    with gateway(**settings) as (client, store, _):
        for _ in range(PRODUCTION_TEAMS_PER_MINUTE):
            assert client.post("/api/eval/team").status_code == 200
        assert client.post("/api/eval/team").status_code == 429
    assert len(store.teams) == PRODUCTION_TEAMS_PER_MINUTE


def test_migration_gets_no_provider_keys_or_pepper() -> None:
    text = (ROOT / "deploy" / "compose.yaml").read_text(encoding="utf-8")
    shared = text.split("x-dependency-environment:")[1].split("x-app-environment:")[0]
    migrate = text.split("\n  migrate:\n")[1].split("\n  gateway:\n")[0]
    assert "environment: *dependency-environment" in migrate
    for name in ("API_KEY", "PEPPER", "EVAL"):
        assert name not in shared
