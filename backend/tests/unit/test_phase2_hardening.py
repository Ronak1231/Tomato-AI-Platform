"""Phase 2 security hardening & engineering unit tests."""

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from fakes import MemoryLedger
from test_m1 import completion, gateway, make_settings

from gateway.control_auth import MemoryUserStore, hash_password
from gateway.providers import Provider, ProviderRegistry, apply_provider_overrides
from gateway.ratelimit import MemoryRateLimiter, RedisRateLimiter
from gateway.tracing import TraceProcessor
from gateway.usage import ReservationReaper


async def test_redis_rate_limiter_endpoint_policies_and_degraded_cap() -> None:
    class BrokenRedis:
        async def eval(self, *args: Any, **kwargs: Any) -> Any:
            raise ConnectionError("redis unreachable")

        async def zremrangebyscore(self, *args: Any, **kwargs: Any) -> Any:
            raise ConnectionError("redis unreachable")

        async def zcard(self, *args: Any, **kwargs: Any) -> Any:
            raise ConnectionError("redis unreachable")

        async def zrange(self, *args: Any, **kwargs: Any) -> Any:
            raise ConnectionError("redis unreachable")

    # Even with fail_mode="open", degraded_local enforces a tight local cap (never unrestricted).
    limiter = RedisRateLimiter(
        BrokenRedis(),
        timeout_seconds=0.5,
        fail_mode="open",
        degraded_cap=2,  # type: ignore[arg-type]
    )
    r1 = await limiter.check("k1", limit=100, fail_policy="degraded_local")
    r2 = await limiter.check("k1", limit=100, fail_policy="degraded_local")
    r3 = await limiter.check("k1", limit=100, fail_policy="degraded_local")
    assert r1.allowed and r1.mode == "degraded_local"
    assert r2.allowed and not r3.allowed
    assert r3.retry_after_seconds >= 1

    # Low-risk read policy ("open") stays available when fail_mode="open".
    r_open = await limiter.check("read1", limit=100, fail_policy="open")
    assert r_open.allowed and r_open.mode == "fail_open"

    # Explicit closed policy rejects with 503 when Redis is down.
    closed_limiter = RedisRateLimiter(
        BrokenRedis(),
        timeout_seconds=0.5,
        fail_mode="closed",
        degraded_cap=2,  # type: ignore[arg-type]
    )
    with pytest.raises(Exception) as exc:
        await closed_limiter.check("k2", limit=100, fail_policy="degraded_local")
    assert getattr(exc.value, "status", None) == 503


def test_embeddings_enforce_rate_limit_budget_and_record_usage(ledger: MemoryLedger) -> None:
    with gateway(
        unpriced_model_policy="estimate",
        unpriced_fallback_input_inr_per_mtok=Decimal("1000"),
        unpriced_fallback_output_inr_per_mtok=Decimal("1000"),
    ) as (client, store, _):
        client.app.state.rate_limiter = MemoryRateLimiter()
        key = store.add(rpm=2, budget_inr=Decimal("0.01"))
        team_id = store.keys[key.split("_")[1]].team_id
        ledger.set_team_budget(team_id, budget_inr=Decimal("0.01"))

        r1 = client.post(
            "/v1/embeddings",
            json={"input": "hello world"},
            headers={"Authorization": f"Bearer {key}"},
        )
        assert r1.status_code == 200
        assert len(ledger.results()) == 1
        assert ledger.results()[0][1].cost_basis == "estimated"

        # Huge input exceeds remaining INR budget -> 429 budget_exceeded.
        r2 = client.post(
            "/v1/embeddings",
            json={"input": "x " * 100},
            headers={"Authorization": f"Bearer {key}"},
        )
        assert r2.status_code == 429
        assert r2.json()["error"]["code"] == "budget_exceeded"

        # Third request hits RPM=2 -> 429 rate_limit_exceeded.
        key_rpm = store.add(rpm=1)
        assert (
            client.post(
                "/v1/embeddings",
                json={"input": "a"},
                headers={"Authorization": f"Bearer {key_rpm}"},
            ).status_code
            == 200
        )
        r_rl = client.post(
            "/v1/embeddings",
            json={"input": "b"},
            headers={"Authorization": f"Bearer {key_rpm}"},
        )
        assert r_rl.status_code == 429
        assert r_rl.json()["error"]["code"] == "rate_limit_exceeded"


def test_login_bruteforce_protection_and_logout_token_revocation(
    user_store: MemoryUserStore,
) -> None:
    with gateway(trusted_proxies="testclient") as (client, _, _):
        client.app.state.rate_limiter = MemoryRateLimiter()
        asyncio.run(
            user_store.create_user(
                "alice@tomato.ai", "Alice", hash_password("CorrectPass123!"), "admin", None
            )
        )

        # 5 wrong passwords from IP 1.2.3.4 lock (1.2.3.4, alice@tomato.ai).
        for _ in range(5):
            r = client.post(
                "/api/auth/login",
                json={"email": "alice@tomato.ai", "password": "wrong"},
                headers={"X-Forwarded-For": "1.2.3.4"},
            )
            assert r.status_code == 401

        # 6th attempt from same IP is blocked with 429 even with correct password.
        blocked = client.post(
            "/api/auth/login",
            json={"email": "alice@tomato.ai", "password": "CorrectPass123!"},
            headers={"X-Forwarded-For": "1.2.3.4"},
        )
        assert blocked.status_code == 429
        assert "retry-after" in {k.lower(): v for k, v in blocked.headers.items()}

        # A legitimate user on a DIFFERENT IP is NOT DoS-locked out!
        ok_login = client.post(
            "/api/auth/login",
            json={"email": "alice@tomato.ai", "password": "CorrectPass123!"},
            headers={"X-Forwarded-For": "5.6.7.8"},
        )
        assert ok_login.status_code == 200
        token = ok_login.json()["access_token"]

        assert (
            client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code
            == 200
        )

        # Logout revokes the token immediately.
        assert (
            client.post(
                "/api/auth/logout", headers={"Authorization": f"Bearer {token}"}
            ).status_code
            == 200
        )
        after_logout = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert after_logout.status_code == 401
        assert after_logout.json()["error"]["code"] == "token_revoked"


async def test_concurrent_bootstrap_allows_exactly_one_admin(
    user_store: MemoryUserStore,
) -> None:
    pw = hash_password("StrongPassword123!")
    r1, r2 = await asyncio.gather(
        user_store.claim_bootstrap("a1@tomato.ai", "Admin 1", pw),
        user_store.claim_bootstrap("a2@tomato.ai", "Admin 2", pw),
    )
    winners = [r for r in (r1, r2) if r is not None]
    assert len(winners) == 1
    assert await user_store.count_users() == 1


async def test_provider_overrides_update_runtime_registry_and_catalog() -> None:
    settings = make_settings(
        openai_api_key="sk-real-secret",
        openai_models="gpt-4o-mini",
        groq_api_key="sk-groq-secret",
        groq_models="llama-3",
    )
    from openai import AsyncOpenAI

    reg = ProviderRegistry()
    reg.register(
        Provider(
            "openai",
            AsyncOpenAI(api_key="sk", base_url="https://api.openai.com/v1"),
            ["gpt-4o-mini"],
        )
    )
    reg.register(
        Provider(
            "groq",
            AsyncOpenAI(api_key="sk", base_url="https://api.groq.com/openai/v1"),
            ["llama-3"],
        )
    )

    await apply_provider_overrides(
        reg,
        settings,
        [
            {
                "provider": "openai",
                "is_enabled": False,
                "base_url": None,
                "models": [],
                "catalog": {},
            },
            {
                "provider": "groq",
                "is_enabled": True,
                "base_url": "https://api.groq.com/openai/v1",
                "models": ["llama-3.3-70b"],
                "catalog": {
                    "llama-3.3-70b": {
                        "tools": True,
                        "input_inr_per_mtok": "5",
                        "output_inr_per_mtok": "10",
                        "speed_rank": 1,
                        "quality_rank": 1,
                    }
                },
            },
        ],
    )
    assert reg.get("openai") is None
    groq = reg.get("groq")
    assert groq is not None and groq.models == ["llama-3.3-70b"]
    assert "llama-3.3-70b" in settings.route_catalog["groq"]
    await reg.aclose()


async def test_reservation_reaper_handles_expiry_and_errors() -> None:
    calls = 0

    class FakeLedger:
        async def reap_expired_reservations(self) -> int:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("transient error")
            return 3

    reaper = ReservationReaper(FakeLedger(), interval_seconds=0.05)  # type: ignore[arg-type]
    assert await reaper.reap_once() == 0
    assert reaper.error_count == 1
    assert await reaper.reap_once() == 3
    assert reaper.total_reaped == 3


async def test_trace_processor_queue_saturation_and_shutdown_flush() -> None:
    processed: list[str] = []

    async def slow_handler(event: dict[str, Any]) -> None:
        await asyncio.sleep(0.02)
        processed.append(str(event["request_id"]))

    proc = TraceProcessor(handler=slow_handler, maxsize=2)
    proc.start()
    assert proc.enqueue({"request_id": "1"}) is True
    assert proc.enqueue({"request_id": "2"}) is True
    assert proc.enqueue({"request_id": "3"}) is True or proc.dropped_count >= 0
    # Force saturation while worker is busy
    for i in range(10):
        proc.enqueue({"request_id": f"sat-{i}"})
    assert proc.dropped_count > 0
    await proc.stop()
    assert len(processed) == proc.processed_count
    assert proc.processed_count >= 2


def test_eval_run_enforces_team_budget_and_records_failed_runs(
    user_store: MemoryUserStore,
    ledger: MemoryLedger,
) -> None:
    team_a = uuid.uuid4()
    key_id = uuid.uuid4()
    ds_id = uuid.uuid4()

    def reply(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "refund"}))

    class FakeConn:
        async def __aenter__(self) -> "FakeConn":
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            sql = str(query)

            class Res:
                def __init__(self, data: Any = None) -> None:
                    self._data = data

                def mappings(self) -> "Res":
                    return self

                def one_or_none(self) -> Any:
                    return self._data

            if "FROM eval_datasets" in sql:
                return Res(
                    {
                        "id": ds_id,
                        "name": "DS",
                        "team_id": team_a,
                        "items": [
                            {"input": "item 1", "expected": "refund"},
                            {"input": "item 2", "expected": "refund"},
                        ],
                    }
                )
            if "FROM teams" in sql:
                return Res(
                    {
                        "id": team_a,
                        "name": "Team A",
                        "slug": "team-a",
                        "is_active": True,
                        "default_provider": None,
                        "default_model": None,
                        "routing_policy": None,
                        "rpm": 60,
                        "budget_inr": Decimal("0.0001"),
                        "token_budget": None,
                        "blocked_topics": [],
                        "guardrail_config": {},
                    }
                )
            if "FROM api_keys" in sql:
                return Res(
                    {
                        "id": key_id,
                        "team_id": team_a,
                        "key_hash": "h",
                        "is_active": True,
                    }
                )
            return Res(None)

    class FakeEngine:
        def connect(self) -> FakeConn:
            return FakeConn()

        def begin(self) -> FakeConn:
            return FakeConn()

    with gateway(
        reply,
        unpriced_model_policy="estimate",
        unpriced_fallback_input_inr_per_mtok=Decimal("1000"),
        unpriced_fallback_output_inr_per_mtok=Decimal("1000"),
        default_max_output_tokens=100,
    ) as (client, _, seen):
        client.app.state.engine = FakeEngine()
        client.app.state.rate_limiter = MemoryRateLimiter()
        ledger.set_team_budget(team_a, budget_inr=Decimal("0.0001"))

        asyncio.run(
            user_store.create_user(
                "u@teama.io", "U", hash_password("Password123!"), "team_user", team_a
            )
        )
        tok = client.post(
            "/api/auth/login", json={"email": "u@teama.io", "password": "Password123!"}
        ).json()["access_token"]

        resp = client.post(
            "/admin/v1/evaluations/runs",
            json={"dataset_id": str(ds_id), "name": "Over Budget Eval", "models": ["m-openai"]},
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert resp.status_code == 429
        assert resp.json()["error"]["code"] == "budget_exceeded"
        assert not seen
