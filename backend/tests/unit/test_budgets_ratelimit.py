"""M3 Stage 2/3 tests: monthly INR/token budgets, sliding-window rate limits, and GET /v1/usage."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from fakes import MemoryLedger
from test_m1 import chat, completion, gateway

from gateway.ratelimit import MemoryRateLimiter, RedisRateLimiter
from gateway.usage import budget_month

CATALOG = {
    "openai": {"m-openai": {"input_inr_per_mtok": "100", "output_inr_per_mtok": "200"}},
    "groq": {"m-groq": {"input_inr_per_mtok": "10", "output_inr_per_mtok": "20"}},
}


def ok(_: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json=completion({"role": "assistant", "content": "hi"}))


def test_rate_limit_enforces_per_key_rpm_and_returns_retry_after() -> None:
    now = 1000.0
    limiter = MemoryRateLimiter(clock=lambda: now)
    with gateway(ok) as (client, store, seen):
        client.app.state.rate_limiter = limiter
        key = store.add(rpm=2)
        other_key = store.add(rpm=2)

        r1 = chat(client, key)
        r2 = chat(client, key)
        r3 = chat(client, key)
        assert r1.status_code == 200
        assert r1.headers["x-ratelimit-limit"] == "2"
        assert r1.headers["x-ratelimit-remaining"] == "1"
        assert r2.status_code == 200
        assert r2.headers["x-ratelimit-remaining"] == "0"
        assert r3.status_code == 429
        assert r3.json()["error"]["code"] == "rate_limit_exceeded"
        assert int(r3.headers["retry-after"]) >= 1
        # A different API key has its own isolated window.
        assert chat(client, other_key).status_code == 200
        assert len(seen) == 3

        # Advancing past the 60s sliding window allows requests again.
        now += 61.0
        assert chat(client, key).status_code == 200


async def test_redis_rate_limiter_fail_open_and_fail_closed() -> None:
    class BrokenRedis:
        async def eval(self, *args: Any, **kwargs: Any) -> Any:
            raise ConnectionError("redis down")

    open_limiter = RedisRateLimiter(BrokenRedis(), timeout_seconds=0.5, fail_mode="open")  # type: ignore[arg-type]
    res = await open_limiter.check("k1", limit=10)
    assert res.allowed is True

    closed_limiter = RedisRateLimiter(BrokenRedis(), timeout_seconds=0.5, fail_mode="closed")  # type: ignore[arg-type]
    with pytest.raises(Exception) as exc:
        await closed_limiter.check("k1", limit=10)
    assert getattr(exc.value, "status", None) == 503


def test_inr_budget_reserves_settles_and_blocks_over_limit(ledger: MemoryLedger) -> None:
    with gateway(ok, route_catalog=CATALOG, default_max_output_tokens=100) as (client, store, seen):
        key = store.add(budget_inr=Decimal("0.05"))
        team_id = store.keys[key.split("_")[1]].team_id
        ledger.set_team_budget(team_id, budget_inr=Decimal("0.05"))

        # Conservative reservation: ~66 input + 100 output -> ~0.0266 INR <= 0.05 -> allowed.
        r1 = chat(client, key, max_tokens=100)
        assert r1.status_code == 200
        assert len(seen) == 1

        # Next request with huge max_tokens exceeds remaining 0.05 INR budget.
        r2 = chat(client, key, max_tokens=1000)
        assert r2.status_code == 429
        assert r2.json()["error"]["code"] == "budget_exceeded"
        assert len(seen) == 1


def test_token_budget_blocks_when_exhausted(ledger: MemoryLedger) -> None:
    with gateway(ok, route_catalog=CATALOG, default_max_output_tokens=50) as (client, store, seen):
        key = store.add(token_budget=150)
        team_id = store.keys[key.split("_")[1]].team_id
        ledger.set_team_budget(team_id, token_budget=150)

        assert chat(client, key, max_tokens=50).status_code == 200
        # 5 tokens spent; reserving 65 + 100 > 150 -> rejected.
        r2 = chat(client, key, max_tokens=100)
        assert r2.status_code == 429
        assert r2.json()["error"]["code"] == "budget_exceeded"
        assert len(seen) == 1


async def test_budget_reservation_expiry_and_idempotent_settlement() -> None:
    ledger = MemoryLedger()
    team_id = uuid.uuid4()
    month = budget_month(datetime.now(UTC))
    ledger.set_team_budget(team_id, budget_inr=Decimal("1.0"))

    req1 = uuid.uuid4()
    past = datetime.now(UTC) - timedelta(seconds=10)
    r1 = await ledger.reserve_budget(req1, team_id, month, Decimal("0.9"), 100, past)
    assert r1.allowed

    # Reservation req1 expired, so req2 can still reserve 0.9 INR.
    req2 = uuid.uuid4()
    future = datetime.now(UTC) + timedelta(minutes=5)
    r2 = await ledger.reserve_budget(req2, team_id, month, Decimal("0.9"), 100, future)
    assert r2.allowed
    assert ledger.reservations[req1].status == "expired"

    # Concurrent req3 sees active req2 and is blocked.
    req3 = uuid.uuid4()
    r3 = await ledger.reserve_budget(req3, team_id, month, Decimal("0.2"), 100, future)
    assert not r3.allowed

    # Settling req2 twice is idempotent and frees active reservation.
    await asyncio.gather(ledger.settle_budget(req2), ledger.settle_budget(req2))
    assert ledger.reservations[req2].status == "settled"
    r4 = await ledger.reserve_budget(uuid.uuid4(), team_id, month, Decimal("0.9"), 100, future)
    assert r4.allowed


def test_usage_endpoint_returns_monthly_summary_and_breakdown(ledger: MemoryLedger) -> None:
    with gateway(ok, route_catalog=CATALOG) as (client, store, _):
        key = store.add(budget_inr=Decimal("10.0"), token_budget=10000)
        team_id = store.keys[key.split("_")[1]].team_id
        ledger.set_team_budget(team_id, budget_inr=Decimal("10.0"), token_budget=10000)

        assert chat(client, key).status_code == 200
        resp = client.get("/v1/usage", headers={"Authorization": f"Bearer {key}"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["team_id"] == str(team_id)
        assert data["currency"] == "INR"
        assert data["total_requests"] == 1
        assert data["succeeded_requests"] == 1
        assert data["total_tokens"] == 5
        assert Decimal(data["actual_cost_inr"]) == Decimal("0.0007")
        assert Decimal(data["remaining_budget_inr"]) == Decimal("10.0") - Decimal("0.0007")
        assert data["remaining_tokens"] == 9995
        assert len(data["breakdown"]) == 1
        assert data["breakdown"][0]["provider"] == "openai"

        bad_month = client.get(
            "/v1/usage?month=not-a-month", headers={"Authorization": f"Bearer {key}"}
        )
        assert bad_month.status_code == 400
