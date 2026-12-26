"""Phase 2 security integration tests against live PostgreSQL + pgvector and Redis."""

import asyncio
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.auth import new_team
from gateway.cache import HybridSemanticCache, semantic_cache
from gateway.config import Settings, get_settings
from gateway.control_auth import SqlUserStore, hash_password, issue_token
from gateway.db import SqlTeamStore, api_keys
from gateway.dependencies import create_engine, create_redis
from gateway.main import create_app
from gateway.refund_agent import execute_refund_tool, refund_orders

pytestmark = pytest.mark.integration

ALEMBIC_INI = Path(__file__).parents[2] / "alembic.ini"
PEPPER = "integration-sec2-pepper-" + "x" * 32


@pytest.fixture
def settings() -> Settings:
    command.upgrade(Config(str(ALEMBIC_INI)), "head")
    return get_settings().model_copy(
        update={
            "api_key_pepper": SecretStr(PEPPER),
            "admin_jwt_secret": SecretStr("jwt-sec2-integration-" + "y" * 32),
            "max_active_keys_per_team": 2,
        }
    )


@pytest.fixture
async def engine(settings: Settings) -> Any:
    eng = create_engine(settings)
    yield eng
    await eng.dispose()


async def test_concurrent_api_key_creation_respects_max_cap_in_postgres(
    settings: Settings, engine: AsyncEngine
) -> None:
    team_store = SqlTeamStore(engine)
    user_store = SqlUserStore(engine)
    _, team = new_team(settings, f"cap-{uuid.uuid4().hex[:6]}")
    await team_store.create_team(team)
    rec = await team_store.find_key(team.key_prefix)
    assert rec is not None
    team_id = rec.team_id
    user = await user_store.create_user(
        f"cap-{uuid.uuid4().hex[:6]}@tomato.ai",
        "Cap User",
        hash_password("StrongPass123!"),
        "team_user",
        team_id=team_id,
    )
    tok = issue_token(settings, user.id, user.email, "team_user", team_id)

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        app.state.settings = settings
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
            headers = {"Authorization": f"Bearer {tok}"}
            # Team starts with 1 key and max_active_keys_per_team=2: only 1 concurrent add wins.
            r1, r2 = await asyncio.gather(
                client.post(
                    f"/admin/v1/teams/{team_id}/keys",
                    json={"name": "k2"},
                    headers=headers,
                ),
                client.post(
                    f"/admin/v1/teams/{team_id}/keys",
                    json={"name": "k3"},
                    headers=headers,
                ),
            )
        assert sorted([r1.status_code, r2.status_code]) == [201, 429]

    async with engine.connect() as conn:
        active_cnt = int(
            (
                await conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(api_keys)
                    .where(api_keys.c.team_id == team_id, api_keys.c.is_active.is_(True))
                )
            )
            or 0
        )
    assert active_cnt == 2


async def test_concurrent_refund_and_cache_pii_redaction_in_postgres_redis(
    settings: Settings, engine: AsyncEngine
) -> None:
    redis = create_redis(settings)
    team_store = SqlTeamStore(engine)
    _, team_a = new_team(settings, f"refa-{uuid.uuid4().hex[:6]}")
    _, team_b = new_team(settings, f"refb-{uuid.uuid4().hex[:6]}")
    await team_store.create_team(team_a)
    await team_store.create_team(team_b)
    rec_a = await team_store.find_key(team_a.key_prefix)
    rec_b = await team_store.find_key(team_b.key_prefix)
    assert rec_a is not None and rec_b is not None
    team_a_id = rec_a.team_id
    team_b_id = rec_b.team_id

    oid = f"ORD-INT-{uuid.uuid4().hex[:6].upper()}"
    async with engine.begin() as conn:
        await conn.execute(
            refund_orders.insert().values(
                order_id=oid,
                team_id=team_a_id,
                customer_name="Int Buyer",
                customer_email="buyer@int.test",
                amount_inr=Decimal("300.00"),
                refunded_amount_inr=Decimal("0.00"),
                status="refund_requested",
                item_name="Masala Chai",
                reason="Leaked",
                resolution_note="",
                days_since_delivery=1,
            )
        )

    try:
        # Cross-team access fails in real PostgreSQL.
        denied = await execute_refund_tool(
            engine,
            "issue_refund",
            {"order_id": oid, "refund_amount_inr": 300.0, "note": "steal"},
            allowed_order_id=oid,
            allowed_team_id=team_b_id,
            is_admin=False,
        )
        assert "Security check failed" in denied["error"]

        # Real PostgreSQL FOR UPDATE prevents concurrent double refund.
        r1, r2 = await asyncio.gather(
            execute_refund_tool(
                engine,
                "issue_refund",
                {"order_id": oid, "refund_amount_inr": 300.0, "note": "r1"},
                allowed_order_id=oid,
                allowed_team_id=team_a_id,
                is_admin=False,
            ),
            execute_refund_tool(
                engine,
                "issue_refund",
                {"order_id": oid, "refund_amount_inr": 300.0, "note": "r2"},
                allowed_order_id=oid,
                allowed_team_id=team_a_id,
                is_admin=False,
            ),
        )
        assert sorted([r1.get("status", "err"), r2.get("status", "err")]) == ["err", "refunded"]

        cache = HybridSemanticCache(engine, redis, timeout_seconds=2.0)
        ck = uuid.uuid4().hex
        await cache.store(
            team_a_id,
            "gpt-4o-mini",
            ck,
            "My email is aarav@example.in",
            {"choices": [{"message": {"content": "PAN ABCDE1234F confirmed"}}]},
            60,
        )
        cached_raw = await redis.get(f"tap:cache:{team_a_id}:{ck}")
        assert cached_raw is not None
        assert "ABCDE1234F" not in str(cached_raw)
        async with engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        sa.select(semantic_cache).where(semantic_cache.c.cache_key == ck)
                    )
                )
                .mappings()
                .one()
            )
        assert "aarav@example.in" not in row["prompt_text"]
        assert "ABCDE1234F" not in json.dumps(row["response_json"])
    finally:
        await redis.aclose()
