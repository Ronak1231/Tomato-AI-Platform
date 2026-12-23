"""Live PostgreSQL integration tests for migration 0009 (A/B, Shadow) and MCP analytics."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from test_stack import ALEMBIC_INI

from gateway.auth import generate_key, hash_key
from gateway.config import Settings, get_settings
from gateway.db import api_keys, teams
from gateway.dependencies import create_engine
from gateway.experiments import AbObservation, ShadowComparison, SqlExperimentStore
from gateway.mcp_server import McpPrincipal, SqlMcpAnalyticsStore, handle_mcp_payload
from gateway.usage import budget_month, usage_attempts, usage_requests

pytestmark = pytest.mark.integration


def test_mcp_ab_and_shadow_against_live_postgres() -> None:
    get_settings.cache_clear()
    settings: Settings = get_settings()
    command.upgrade(Config(str(ALEMBIC_INI)), "head")

    async def exercise() -> None:
        engine = create_engine(settings)
        exp_store = SqlExperimentStore(engine)
        mcp_store = SqlMcpAnalyticsStore(engine)
        t1 = uuid.uuid4()
        t2 = uuid.uuid4()
        k1 = uuid.uuid4()
        k2 = uuid.uuid4()
        req1 = uuid.uuid4()
        req2 = uuid.uuid4()
        now = datetime.now(UTC)
        yesterday = now - timedelta(days=1)
        try:
            async with engine.begin() as conn:
                raw1, pref1 = generate_key()
                raw2, pref2 = generate_key()
                await conn.execute(
                    teams.insert().values(
                        [
                            {"id": t1, "name": "Alpha", "slug": f"alpha-{t1.hex[:6]}"},
                            {"id": t2, "name": "Beta", "slug": f"beta-{t2.hex[:6]}"},
                        ]
                    )
                )
                await conn.execute(
                    api_keys.insert().values(
                        [
                            {
                                "id": k1,
                                "team_id": t1,
                                "name": "k1",
                                "key_prefix": pref1,
                                "key_hash": hash_key(raw1, "test-pepper"),
                            },
                            {
                                "id": k2,
                                "team_id": t2,
                                "name": "k2",
                                "key_prefix": pref2,
                                "key_hash": hash_key(raw2, "test-pepper"),
                            },
                        ]
                    )
                )
                await conn.execute(
                    usage_requests.insert().values(
                        [
                            {
                                "id": req1,
                                "team_id": t1,
                                "api_key_id": k1,
                                "client_request_id": "mcp-1",
                                "stream": False,
                                "status": "succeeded",
                                "created_at": yesterday,
                            },
                            {
                                "id": req2,
                                "team_id": t2,
                                "api_key_id": k2,
                                "client_request_id": "mcp-2",
                                "stream": False,
                                "status": "succeeded",
                                "created_at": yesterday,
                            },
                        ]
                    )
                )
                await conn.execute(
                    usage_attempts.insert().values(
                        [
                            {
                                "id": uuid.uuid4(),
                                "request_id": req1,
                                "team_id": t1,
                                "attempt_number": 1,
                                "provider": "groq",
                                "model": "m1",
                                "status": "succeeded",
                                "input_tokens": 100,
                                "output_tokens": 50,
                                "total_tokens": 150,
                                "cost_inr": Decimal("5.0000"),
                                "cost_basis": "provider_usage",
                                "budget_month": budget_month(yesterday),
                                "created_at": yesterday,
                            },
                            {
                                "id": uuid.uuid4(),
                                "request_id": req2,
                                "team_id": t2,
                                "attempt_number": 1,
                                "provider": "gemini",
                                "model": "m2",
                                "status": "succeeded",
                                "input_tokens": 500,
                                "output_tokens": 500,
                                "total_tokens": 1000,
                                "cost_inr": Decimal("42.5000"),
                                "cost_basis": "provider_usage",
                                "budget_month": budget_month(yesterday),
                                "created_at": yesterday,
                            },
                        ]
                    )
                )

            mcp_res = await handle_mcp_payload(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "top_spending_team",
                        "arguments": {"period": "yesterday", "timezone": "UTC"},
                    },
                },
                mcp_store,
                McpPrincipal(role="admin", team_id=None, actor="admin@test"),
                now_utc=now,
            )
            assert mcp_res is not None
            winner = mcp_res["result"]["structuredContent"]["winner"]
            assert winner["team_name"] == "Beta"
            assert Decimal(winner["spend_inr"]) >= Decimal("42.5000")

            exp = await exp_store.create_experiment(
                name="Pg AB",
                team_id=t1,
                variant_a_provider="groq",
                variant_a_model="m1",
                variant_b_provider="gemini",
                variant_b_model="m2",
                traffic_b_pct=50,
            )
            await exp_store.record_observation(
                AbObservation(
                    experiment_id=exp.id,
                    team_id=t1,
                    request_id="ab-pg-1",
                    variant="B",
                    provider="gemini",
                    model="m2",
                    succeeded=True,
                    latency_ms=12.4,
                    total_tokens=100,
                    cost_inr=Decimal("1.25"),
                )
            )
            metrics = await exp_store.get_metrics(exp.id)
            assert metrics["variant_b"]["requests"] == 1
            promoted = await exp_store.promote_experiment(exp.id, "B")
            assert promoted is not None
            assert promoted.winner_variant == "B"

            async with engine.connect() as conn:
                default_model = await conn.scalar(
                    sa.select(teams.c.default_model).where(teams.c.id == t1)
                )
            assert default_model == "m2"

            await exp_store.upsert_shadow_policy(
                team_id=t1,
                is_enabled=True,
                sample_rate_pct=100,
                candidate_provider="gemini",
                candidate_model="m2",
            )
            await exp_store.record_shadow_result(
                ShadowComparison(
                    team_id=t1,
                    request_id="sh-pg-1",
                    primary_provider="groq",
                    primary_model="m1",
                    primary_latency_ms=10.0,
                    primary_cost_inr=Decimal("0.5"),
                    primary_preview="hello world",
                    candidate_provider="gemini",
                    candidate_model="m2",
                    candidate_latency_ms=18.0,
                    candidate_cost_inr=Decimal("1.0"),
                    candidate_status="succeeded",
                    candidate_preview="hello world",
                    similarity_score=1.0,
                )
            )
            report = await exp_store.shadow_report(t1)
            assert report["total_runs"] >= 1
        finally:
            async with engine.begin() as conn:
                await conn.execute(
                    usage_attempts.delete().where(usage_attempts.c.team_id.in_([t1, t2]))
                )
                await conn.execute(
                    usage_requests.delete().where(usage_requests.c.team_id.in_([t1, t2]))
                )
                await conn.execute(sa.delete(teams).where(teams.c.id.in_([t1, t2])))
            await engine.dispose()

    asyncio.run(exercise())
