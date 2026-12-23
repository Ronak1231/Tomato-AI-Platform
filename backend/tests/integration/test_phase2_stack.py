"""Phase 2 integration tests against real PostgreSQL + pgvector and Redis."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from openai import AsyncOpenAI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.admin import provider_configs
from gateway.auth import new_team
from gateway.cache import HybridSemanticCache, build_cache_key, build_context_hash
from gateway.config import Settings, get_settings
from gateway.control_auth import SqlUserStore, hash_password
from gateway.db import SqlTeamStore
from gateway.dependencies import create_engine, create_redis
from gateway.main import create_app
from gateway.providers import Provider, ProviderRegistry
from gateway.ratelimit import RedisRateLimiter
from gateway.tracing import TraceProcessor
from gateway.usage import (
    RequestRecord,
    SqlUsageLedger,
    budget_events,
    budget_reservations,
    usage_requests,
)

pytestmark = pytest.mark.integration

ALEMBIC_INI = Path(__file__).parents[2] / "alembic.ini"
PEPPER = "integration-pepper-" + "x" * 32


@pytest.fixture
def settings() -> Settings:
    command.upgrade(Config(str(ALEMBIC_INI)), "head")
    return get_settings().model_copy(
        update={
            "api_key_pepper": SecretStr(PEPPER),
            "admin_jwt_secret": SecretStr("jwt-integration-secret-" + "y" * 32),
            "admin_bootstrap_token": SecretStr("boot-secret-12345678"),
        }
    )


@pytest.fixture
async def engine(settings: Settings) -> Any:
    eng = create_engine(settings)
    yield eng
    await eng.dispose()


async def test_atomic_bootstrap_and_jwt_revocation_in_postgres(
    settings: Settings, engine: AsyncEngine
) -> None:
    store = SqlUserStore(engine)
    # Clean bootstrap state for repeatable test runs on disposable DB
    async with engine.begin() as conn:
        await conn.execute(sa.text("TRUNCATE auth_bootstrap, revoked_tokens, users CASCADE"))

    pw = hash_password("StrongAdminPass123!")
    r1, r2 = await asyncio.gather(
        store.claim_bootstrap("first@tomato.ai", "First", pw),
        store.claim_bootstrap("second@tomato.ai", "Second", pw),
    )
    winners = [r for r in (r1, r2) if r is not None]
    assert len(winners) == 1
    assert await store.count_users() == 1

    with TestClient(create_app(settings)) as client:
        login = client.post(
            "/api/auth/login",
            json={"email": winners[0].email, "password": "StrongAdminPass123!"},
        )
        assert login.status_code == 200
        tok = login.json()["access_token"]
        assert (
            client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code
            == 200
        )

        assert (
            client.post("/api/auth/logout", headers={"Authorization": f"Bearer {tok}"}).status_code
            == 200
        )
        after = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"})
        assert after.status_code == 401
        assert after.json()["error"]["code"] == "token_revoked"


async def test_redis_rate_limiter_lua_script_and_pgvector_cache_isolation(
    settings: Settings, engine: AsyncEngine
) -> None:
    redis = create_redis(settings)
    try:
        limiter = RedisRateLimiter(redis, timeout_seconds=2.0, fail_mode="open", degraded_cap=5)
        key_id = f"int-{uuid.uuid4()}"
        r1 = await limiter.check(key_id, limit=2, window_seconds=60)
        r2 = await limiter.check(key_id, limit=2, window_seconds=60)
        r3 = await limiter.check(key_id, limit=2, window_seconds=60)
        assert r1.allowed and r1.mode == "redis"
        assert r2.allowed and r2.remaining == 0
        assert not r3.allowed and r3.retry_after_seconds >= 1

        cache = HybridSemanticCache(engine, redis, timeout_seconds=2.0)
        team_store = SqlTeamStore(engine)
        _, t1 = new_team(settings, "cache-t1")
        _, t2 = new_team(settings, "cache-t2")
        await team_store.create_team(t1)
        await team_store.create_team(t2)
        k1 = await team_store.find_key(t1.key_prefix)
        k2 = await team_store.find_key(t2.key_prefix)
        assert k1 is not None and k2 is not None

        msgs = [
            {"role": "system", "content": "Be concise."},
            {"role": "user", "content": "Cancel my subscription."},
        ]
        ck, ptxt = build_cache_key(k1.team_id, "m-openai", msgs, {})
        ctx = build_context_hash(msgs, {})
        await cache.store(k1.team_id, "m-openai", ck, ptxt, {"ok": 1}, 60, context_hash=ctx)

        # Team 1 exact hit
        hit1 = await cache.lookup(
            k1.team_id, "m-openai", ck, ptxt, context_hash=ctx, allow_semantic=True, threshold=0.92
        )
        assert hit1 is not None and hit1.hit_type == "exact"

        # Opposite intent ("Renew my subscription.") never matches Team 1's cached Cancel answer
        opp_msgs = [
            {"role": "system", "content": "Be concise."},
            {"role": "user", "content": "Renew my subscription."},
        ]
        opp_ck, opp_ptxt = build_cache_key(k1.team_id, "m-openai", opp_msgs, {})
        assert (
            await cache.lookup(
                k1.team_id,
                "m-openai",
                opp_ck,
                opp_ptxt,
                context_hash=build_context_hash(opp_msgs, {}),
                allow_semantic=True,
                threshold=0.50,
            )
            is None
        )

        # Team 2 cannot access Team 1's cached entry
        assert (
            await cache.lookup(
                k2.team_id,
                "m-openai",
                ck,
                ptxt,
                context_hash=ctx,
                allow_semantic=True,
                threshold=0.50,
            )
            is None
        )
    finally:
        await redis.aclose()


async def test_concurrent_reap_and_overview_sql_aggregation(
    settings: Settings, engine: AsyncEngine
) -> None:
    team_store = SqlTeamStore(engine)
    _, team = new_team(settings, "reap-overview")
    await team_store.create_team(team)
    key = await team_store.find_key(team.key_prefix)
    assert key is not None

    ledger = SqlUsageLedger(engine)
    req_id = uuid.uuid4()
    await ledger.create_request(RequestRecord(req_id, key.team_id, key.key_id, "reap-1", False))
    past = datetime.now(UTC) - timedelta(minutes=1)
    async with engine.begin() as conn:
        await conn.execute(
            budget_reservations.insert().values(
                id=uuid.uuid4(),
                request_id=req_id,
                team_id=key.team_id,
                budget_month=datetime.now(UTC).date().replace(day=1),
                reserved_inr=Decimal("5.0"),
                reserved_tokens=500,
                status="active",
                expires_at=past,
            )
        )

    # Concurrent reapers must reap the expired reservation at most once (no double event)
    c1, c2 = await asyncio.gather(
        ledger.reap_expired_reservations(), ledger.reap_expired_reservations()
    )
    assert c1 + c2 >= 1
    async with engine.connect() as conn:
        req_status = await conn.scalar(
            sa.select(usage_requests.c.status).where(usage_requests.c.id == req_id)
        )
        assert req_status == "interrupted"
        ev_count = await conn.scalar(
            sa.select(sa.func.count())
            .select_from(budget_events)
            .where(budget_events.c.team_id == key.team_id, budget_events.c.event_type == "expired")
        )
        assert ev_count == 1

    # Verify TraceProcessor async persistence & SQL overview percentile_cont endpoint
    proc = TraceProcessor(ledger=ledger)
    proc.start()
    trace_req = RequestRecord(
        uuid.uuid4(),
        key.team_id,
        key.key_id,
        "trace-pg-1",
        False,
        provider="cache",
        model="m-openai",
    )
    proc.enqueue(
        {
            "kind": "cache_hit",
            "request_id": "trace-pg-1",
            "record": trace_req,
            "trace": {
                "provider": "cache",
                "model": "m-openai",
                "cache_hit": True,
                "cache_type": "exact",
                "latency_ms": 12.5,
            },
        }
    )
    await proc.stop()

    async with engine.connect() as conn:
        persisted = await conn.scalar(
            sa.select(usage_requests.c.status).where(usage_requests.c.id == trace_req.id)
        )
        assert persisted == "succeeded"


def test_schema_repair_and_provider_reload_against_live_postgres(settings: Settings) -> None:
    calls = 0

    def reply(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        msg = "bad" if calls == 1 else '{"ok": true}'
        return httpx2.Response(
            200,
            json={
                "id": "c1",
                "object": "chat.completion",
                "created": 1,
                "model": json.loads(request.content)["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": msg},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4},
            },
        )

    team_settings = settings.model_copy(
        update={
            "openai_api_key": SecretStr("sk-test-key"),
            "openai_models": "m-openai",
            "cache_enabled": False,
        }
    )
    with TestClient(create_app(team_settings)) as client:
        # Mock HTTP transport for openai provider
        reg = ProviderRegistry()
        reg.register(
            Provider(
                "openai",
                AsyncOpenAI(
                    api_key="sk-test-key",
                    base_url="https://api.openai.com/v1",
                    max_retries=0,
                    http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(reply)),
                ),
                ["m-openai"],
            )
        )
        client.app.state.providers = reg

        # Create team & key
        _, team = new_team(team_settings, "repair-e2e")
        # Re-use SqlTeamStore with a raw generated key
        from gateway.auth import generate_key, hash_key
        from gateway.db import NewTeam

        raw_key, prefix = generate_key()
        t_obj = NewTeam(
            "repair-e2e", f"repair-{uuid.uuid4().hex[:6]}", prefix, hash_key(raw_key, PEPPER)
        )
        client.portal.call(client.app.state.store.create_team, t_obj)

        schema = {
            "type": "json_schema",
            "json_schema": {
                "name": "s",
                "schema": {
                    "type": "object",
                    "required": ["ok"],
                    "properties": {"ok": {"type": "boolean"}},
                },
            },
        }
        resp = client.post(
            "/v1/chat/completions",
            json={
                "model": "m-openai",
                "messages": [{"role": "user", "content": "hi"}],
                "response_format": schema,
            },
            headers={"Authorization": f"Bearer {raw_key}"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["choices"][0]["message"]["content"] == '{"ok": true}'

        # Also exercise SQL overview aggregation endpoint with real Postgres percentile_cont
        async def ensure_admin() -> str:
            store = SqlUserStore(client.app.state.engine)
            u = await store.find_by_email("overview-admin@tomato.ai")
            if u is None:
                u = await store.create_user(
                    "overview-admin@tomato.ai", "OA", hash_password("AdminPass123!"), "admin", None
                )
            return u.email

        admin_email = client.portal.call(ensure_admin)
        login_res = client.post(
            "/api/auth/login", json={"email": admin_email, "password": "AdminPass123!"}
        )
        assert login_res.status_code == 200
        admin_tok = str(login_res.json()["access_token"])
        ov = client.get(
            "/admin/v1/overview?days=30", headers={"Authorization": f"Bearer {admin_tok}"}
        )
        assert ov.status_code == 200, ov.text
        assert ov.json()["total_requests"] >= 1

        # Verify PUT /admin/v1/providers/{provider} persists and reloads runtime registry
        upd = client.put(
            "/admin/v1/providers/openai",
            json={
                "is_enabled": True,
                "base_url": "https://api.openai.com/v1",
                "models": ["m-openai-reloaded"],
                "catalog": {},
            },
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert upd.status_code == 200
        assert upd.json()["reloaded"] is True
        reloaded_provider = client.app.state.providers.get("openai")
        assert reloaded_provider is not None
        assert reloaded_provider.models == ["m-openai-reloaded"]

        # Clean up provider_configs override table if touched
        async def cleanup_ov() -> None:
            async with client.app.state.engine.begin() as conn:
                await conn.execute(provider_configs.delete())

        client.portal.call(cleanup_ov)
