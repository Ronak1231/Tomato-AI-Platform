"""Per-team routing against a real database. Providers are mocked: no provider calls."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import httpx2
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from openai import AsyncOpenAI
from pydantic import SecretStr
from sqlalchemy.exc import DBAPIError

from gateway.auth import hash_key, new_team
from gateway.config import RouteCatalogEntry, Settings, get_settings
from gateway.db import NewTeam, SqlTeamStore
from gateway.dependencies import create_engine
from gateway.main import create_app
from gateway.providers import Provider, ProviderRegistry

pytestmark = pytest.mark.integration

ALEMBIC_INI = Path(__file__).parents[2] / "alembic.ini"
PEPPER = "integration-pepper-" + "x" * 32
T = TypeVar("T")


@pytest.fixture
def settings() -> Settings:
    command.upgrade(Config(str(ALEMBIC_INI)), "head")
    return get_settings().model_copy(update={"api_key_pepper": SecretStr(PEPPER)})


def with_store(settings: Settings, operation: Callable[[SqlTeamStore], Awaitable[T]]) -> T:
    async def run() -> T:
        engine = create_engine(settings)
        try:
            return await operation(SqlTeamStore(engine))
        finally:
            await engine.dispose()

    return asyncio.run(run())


def create(settings: Settings, **changes: Any) -> tuple[str, NewTeam]:
    key, team = new_team(settings, "routing-test")
    team = NewTeam(**(vars(team) | changes))
    with_store(settings, lambda store: store.create_team(team))
    return key, team


def policy_of(settings: Settings, team: NewTeam) -> str | None:
    record = with_store(settings, lambda store: store.find_key(team.key_prefix))
    assert record is not None
    assert record.key_hash == team.key_hash
    return record.routing_policy


def has_policy_column(settings: Settings) -> bool:
    query = sa.text(
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'teams' AND column_name = 'routing_policy'"
    )

    async def run(store: SqlTeamStore) -> bool:
        async with store.engine.connect() as connection:
            return bool(await connection.scalar(query))

    return with_store(settings, run)


def test_policy_is_stored_per_team(settings: Settings) -> None:
    _, first = create(settings, routing_policy="cheapest")
    _, second = create(settings, routing_policy="fastest")
    _, plain = create(settings)
    assert [policy_of(settings, t) for t in (first, second, plain)] == ["cheapest", "fastest", None]

    assert with_store(settings, lambda s: s.set_routing_policy(first.slug, "best"))
    assert [policy_of(settings, t) for t in (first, second, plain)] == ["best", "fastest", None]

    assert with_store(settings, lambda s: s.set_routing_policy(first.slug, None))
    assert policy_of(settings, first) is None
    assert not with_store(settings, lambda s: s.set_routing_policy("no-such-team", "best"))


@pytest.mark.parametrize(
    "changes",
    [
        {"routing_policy": "random"},
        {"routing_policy": "best", "default_provider": "openai"},
        {"routing_policy": "best", "default_model": "m-openai"},
        {"routing_policy": "best", "default_model": ""},
    ],
)
def test_the_database_rejects_bad_policies(settings: Settings, changes: dict[str, str]) -> None:
    with pytest.raises(DBAPIError):
        create(settings, **changes)


def test_a_team_with_a_default_cannot_get_a_policy(settings: Settings) -> None:
    _, team = create(settings, default_provider="openai")
    with pytest.raises(DBAPIError):
        with_store(settings, lambda s: s.set_routing_policy(team.slug, "best"))
    assert policy_of(settings, team) is None


def test_downgrade_keeps_teams_and_upgrade_restores_the_column(settings: Settings) -> None:
    config = Config(str(ALEMBIC_INI))
    _, team = create(settings, routing_policy="best")
    try:
        command.downgrade(config, "0002")
        assert not has_policy_column(settings)
    finally:
        command.upgrade(config, "head")
    assert has_policy_column(settings)
    # The team survives. Its policy does not: a downgrade loses every stored policy.
    assert policy_of(settings, team) is None


def test_requests_follow_the_stored_policy(settings: Settings) -> None:
    seen: list[str] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.url.host.removesuffix(".invalid"))
        message = {"role": "assistant", "content": "hi"}
        return httpx2.Response(
            200,
            json={
                "id": "c",
                "object": "chat.completion",
                "created": 1,
                "model": json.loads(request.content)["model"],
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            },
        )

    registry = ProviderRegistry()
    for name in ("openai", "groq"):
        client = AsyncOpenAI(
            api_key="unused",
            base_url=f"https://{name}.invalid/v1",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(reply)),
        )
        registry.register(Provider(name, client, [f"m-{name}"]))
    catalog = {
        "openai": {"m-openai": RouteCatalogEntry(speed_rank=1, quality_rank=2)},
        "groq": {"m-groq": RouteCatalogEntry(speed_rank=2, quality_rank=1)},
    }
    routed = settings.model_copy(update={"route_catalog": catalog, "routing_policy": None})
    fast_key, fast = create(settings, routing_policy="fastest")
    best_key, _ = create(settings, routing_policy="best")
    assert hash_key(fast_key, PEPPER) == fast.key_hash

    with TestClient(create_app(routed)) as http:
        http.app.state.providers = registry

        def ask(key: str) -> None:
            response = http.post(
                "/v1/chat/completions",
                json={"model": "auto", "messages": [{"role": "user", "content": "x"}]},
                headers={"Authorization": f"Bearer {key}"},
            )
            assert response.status_code == 200, response.text

        ask(fast_key)
        ask(best_key)
        assert seen == ["openai", "groq"]
        # A change applies to the next request, without a restart.
        store = http.app.state.store
        assert http.portal.call(store.set_routing_policy, fast.slug, "best")
        ask(fast_key)
    assert seen == ["openai", "groq", "groq"]
