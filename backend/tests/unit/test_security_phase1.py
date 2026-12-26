"""Security Phase 1 regression tests: SEC-01 (JWT revocation), SEC-02 (eval revoked keys),
SEC-03 (trusted-proxy client IP & throttling), and SEC-04 (team/key/MCP rate limits).
"""

import asyncio
import json
import uuid
from typing import Any

import httpx2
import pytest
from starlette.requests import Request
from test_m1 import PEPPER, completion, gateway, make_settings

from gateway.auth import generate_key, hash_key
from gateway.control_auth import MemoryUserStore, _client_ip, hash_password
from gateway.db import KeyRecord
from gateway.main import create_app
from gateway.ratelimit import MemoryRateLimiter, RedisRateLimiter


class _FakeSharedRedis:
    """In-memory ZSET/KV simulator shared across simulated workers."""

    def __init__(self, *, fail_revoked: bool = False) -> None:
        self.kv: dict[str, str] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.fail_revoked = fail_revoked

    async def get(self, key: str) -> str | None:
        if self.fail_revoked:
            raise ConnectionError("redis get unavailable")
        return self.kv.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        del ex
        self.kv[key] = value

    async def eval(self, script: str, numkeys: int, *args: str) -> Any:
        del script, numkeys
        rkey = args[0]
        now = float(args[1])
        window = float(args[2])
        limit = int(args[3])
        cutoff = now - window
        bucket = {m: s for m, s in self.zsets.setdefault(rkey, {}).items() if s > cutoff}
        self.zsets[rkey] = bucket
        is_check_and_add = len(args) >= 5
        if len(bucket) >= limit:
            oldest = min(bucket.values()) if bucket else now
            retry_ms = max(1000, int((oldest + window) - now))
            return [0, 0, retry_ms] if is_check_and_add else retry_ms
        if not is_check_and_add:
            return 0
        bucket[args[4]] = now
        return [1, limit - len(bucket), 0]


# --- SEC-01: JWT Revocation Enforcement ---


def test_sec01_mcp_and_control_plane_enforce_jwt_revocation(
    user_store: MemoryUserStore,
) -> None:
    redis = _FakeSharedRedis()
    with gateway() as (client, _, _):
        client.app.state.redis = redis
        asyncio.run(
            user_store.create_user(
                "admin@tomato.ai", "Admin", hash_password("StrongPass123!"), "admin"
            )
        )
        tok = client.post(
            "/api/auth/login",
            json={"email": "admin@tomato.ai", "password": "StrongPass123!"},
        ).json()["access_token"]

        mcp_body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        ok = client.post("/mcp", json=mcp_body, headers={"Authorization": f"Bearer {tok}"})
        assert ok.status_code == 200

        # Track DB revocation lookups to verify positive Redis hit avoids DB calls.
        db_checks = 0
        orig_is_revoked = user_store.is_token_revoked

        async def tracked_is_revoked(jti: uuid.UUID) -> bool:
            nonlocal db_checks
            db_checks += 1
            return await orig_is_revoked(jti)

        user_store.is_token_revoked = tracked_is_revoked  # type: ignore[method-assign]

        assert (
            client.post("/api/auth/logout", headers={"Authorization": f"Bearer {tok}"}).status_code
            == 200
        )

        # Revoked JWT must be blocked on POST /mcp AND skip DB when present in Redis.
        revoked_mcp = client.post("/mcp", json=mcp_body, headers={"Authorization": f"Bearer {tok}"})
        assert revoked_mcp.status_code == 401
        assert revoked_mcp.json()["error"]["code"] == "token_revoked"
        assert db_checks == 0

        # If Redis evicts/misses the key, revocation check MUST still query PostgreSQL/store.
        redis.kv.clear()
        still_revoked_mcp = client.post(
            "/mcp", json=mcp_body, headers={"Authorization": f"Bearer {tok}"}
        )
        still_revoked_me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"})
        assert still_revoked_mcp.status_code == 401
        assert still_revoked_me.status_code == 401
        assert db_checks == 2


def test_sec01_revocation_check_fails_closed_when_stores_unavailable(
    user_store: MemoryUserStore,
) -> None:
    with gateway() as (client, _, _):
        client.app.state.redis = _FakeSharedRedis(fail_revoked=True)
        asyncio.run(
            user_store.create_user(
                "admin@tomato.ai", "Admin", hash_password("StrongPass123!"), "admin"
            )
        )
        tok = client.post(
            "/api/auth/login",
            json={"email": "admin@tomato.ai", "password": "StrongPass123!"},
        ).json()["access_token"]

        async def broken_store(_jti: uuid.UUID) -> bool:
            raise ConnectionError("postgres unreachable")

        user_store.is_token_revoked = broken_store  # type: ignore[method-assign]

        r_me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"})
        r_mcp = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert r_me.status_code == 503
        assert r_me.json()["error"]["code"] == "revocation_check_unavailable"
        assert r_mcp.status_code == 503


# --- SEC-02: Revoked API Key Evaluation Access ---


def _eval_engine(team_a: uuid.UUID, ds_id: uuid.UUID, key_rows: list[dict[str, Any]]) -> Any:
    class Res:
        def __init__(self, row: Any = None, all_rows: list[Any] | None = None) -> None:
            self._row = row
            self._all = all_rows if all_rows is not None else ([row] if row else [])

        def mappings(self) -> "Res":
            return self

        def one_or_none(self) -> Any:
            return self._row

        def all(self) -> list[Any]:
            return self._all

        def scalar(self) -> Any:
            return self._row

    class FakeConn:
        async def __aenter__(self) -> "FakeConn":
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Res:
            sql = str(query)
            if "FROM eval_datasets" in sql:
                return Res(
                    {
                        "id": ds_id,
                        "name": "ds",
                        "team_id": team_a,
                        "items": [{"input": "hello", "expected": "ok"}],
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
                        "budget_inr": None,
                        "token_budget": None,
                        "blocked_topics": [],
                        "guardrail_config": {},
                    }
                )
            if "FROM api_keys" in sql:
                active_only = (
                    "api_keys.is_active IS true" in sql or "is_active" in sql and "WHERE" in sql
                )
                if active_only:
                    matched = [r for r in key_rows if r.get("is_active")]
                    return Res(matched[0] if matched else None)
                return Res(key_rows[0] if key_rows else None)
            return Res(None)

    class FakeEngine:
        def connect(self) -> FakeConn:
            return FakeConn()

        def begin(self) -> FakeConn:
            return FakeConn()

    return FakeEngine()


def test_sec02_evaluation_requires_active_team_api_key_and_rejects_revoked(
    user_store: MemoryUserStore,
) -> None:
    team_a = uuid.uuid4()
    other_team = uuid.uuid4()
    ds_id = uuid.uuid4()

    def ok(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "ok"}))

    with gateway(ok) as (client, _, seen):
        asyncio.run(
            user_store.create_user(
                "teama@tomato.ai", "User A", hash_password("Password123!"), "team_user", team_a
            )
        )
        tok = client.post(
            "/api/auth/login", json={"email": "teama@tomato.ai", "password": "Password123!"}
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        # Case 1: Only revoked keys -> 403 and zero upstream LLM calls.
        client.app.state.engine = _eval_engine(
            team_a,
            ds_id,
            [{"id": uuid.uuid4(), "team_id": team_a, "key_hash": "h", "is_active": False}],
        )
        r_revoked = client.post(
            "/admin/v1/evaluations/runs",
            json={"dataset_id": str(ds_id), "name": "Revoked Key Run", "models": ["m-openai"]},
            headers=headers,
        )
        assert r_revoked.status_code == 403
        assert r_revoked.json()["error"]["code"] == "active_team_key_required"
        assert len(seen) == 0

        # Case 2: No API keys at all -> 403.
        client.app.state.engine = _eval_engine(team_a, ds_id, [])
        r_missing = client.post(
            "/admin/v1/evaluations/runs",
            json={"dataset_id": str(ds_id), "name": "No Key Run", "models": ["m-openai"]},
            headers=headers,
        )
        assert r_missing.status_code == 403
        assert len(seen) == 0

        # Case 3: Cross-team body.team_id still rejected -> 403.
        client.app.state.engine = _eval_engine(
            team_a,
            ds_id,
            [{"id": uuid.uuid4(), "team_id": team_a, "key_hash": "h", "is_active": True}],
        )
        r_cross = client.post(
            "/admin/v1/evaluations/runs",
            json={
                "dataset_id": str(ds_id),
                "team_id": str(other_team),
                "name": "Cross Team",
                "models": ["m-openai"],
            },
            headers=headers,
        )
        assert r_cross.status_code == 403

        # Case 4: Active key present -> 201 completed.
        r_ok = client.post(
            "/admin/v1/evaluations/runs",
            json={"dataset_id": str(ds_id), "name": "Active Key Run", "models": ["m-openai"]},
            headers=headers,
        )
        assert r_ok.status_code == 201
        assert r_ok.json()["status"] == "completed"
        assert len(seen) == 1


# --- SEC-03: Trusted Proxy Client IP & Auth Throttling ---


def _build_request(
    peer_host: str,
    xff: str | None,
    *,
    environment: str = "development",
    trusted_proxies: str = "",
) -> Request:
    app = create_app(make_settings(environment=environment, trusted_proxies=trusted_proxies))
    headers = []
    if xff is not None:
        headers.append((b"x-forwarded-for", xff.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/auth/login",
        "headers": headers,
        "client": (peer_host, 12345),
        "app": app,
    }
    return Request(scope)


def test_sec03_client_ip_trusted_proxy_right_to_left_and_direct_spoof_resistance() -> None:
    # Direct untrusted request ignores X-Forwarded-For completely.
    r_direct = _build_request(
        "203.0.113.5", "9.9.9.9, 8.8.8.8", environment="production", trusted_proxies=""
    )
    assert _client_ip(r_direct) == "203.0.113.5"

    # Non-production with empty trusted_proxies ignores X-Forwarded-For too.
    r_dev = _build_request("10.0.0.5", "1.2.3.4", environment="development", trusted_proxies="")
    assert _client_ip(r_dev) == "10.0.0.5"

    # Behind Render internal proxy (10.x in production), right-to-left walk picks real client IP
    # (198.51.100.42) and ignores attacker-spoofed leftmost entries (1.2.3.4, 5.6.7.8).
    r_render = _build_request(
        "10.220.4.12",
        "1.2.3.4, 5.6.7.8, 198.51.100.42, 100.64.0.9",
        environment="production",
        trusted_proxies="",
    )
    assert _client_ip(r_render) == "198.51.100.42"


def test_sec03_spoofed_xff_cannot_bypass_login_lockout_or_bootstrap_throttling(
    user_store: MemoryUserStore,
) -> None:
    with gateway(admin_bootstrap_token="bootstrap-secret-token-1234") as (client, _, _):
        client.app.state.rate_limiter = MemoryRateLimiter()
        asyncio.run(
            user_store.create_user(
                "victim@tomato.ai", "Victim", hash_password("RealPassword123!"), "admin"
            )
        )

        # Rotating X-Forwarded-For does NOT reset login lockout when peer is not a trusted proxy.
        for i in range(5):
            r = client.post(
                "/api/auth/login",
                json={"email": "victim@tomato.ai", "password": "wrong"},
                headers={"X-Forwarded-For": f"100.0.0.{i}"},
            )
            assert r.status_code == 401
        locked = client.post(
            "/api/auth/login",
            json={"email": "victim@tomato.ai", "password": "RealPassword123!"},
            headers={"X-Forwarded-For": "200.0.0.99"},
        )
        assert locked.status_code == 429

        # Rotating X-Forwarded-For also cannot bypass /api/auth/bootstrap throttling (limit=10).
        for i in range(10):
            r_b = client.post(
                "/api/auth/bootstrap",
                json={
                    "email": "hack@tomato.ai",
                    "name": "Hack",
                    "password": "StrongPassword123!",
                    "bootstrap_token": f"wrong-token-{i:08d}",
                },
                headers={"X-Forwarded-For": f"192.0.2.{i}"},
            )
            assert r_b.status_code == 403
        b_locked = client.post(
            "/api/auth/bootstrap",
            json={
                "email": "hack@tomato.ai",
                "name": "Hack",
                "password": "StrongPassword123!",
                "bootstrap_token": "wrong-token-99999999",
            },
            headers={"X-Forwarded-For": "198.51.100.77"},
        )
        assert b_locked.status_code == 429


# --- SEC-04: Team-Level Rate Limiting, Key Creation Caps & MCP Rate Limiting ---


def test_sec04_multiple_team_keys_cannot_multiply_rpm_and_workers_share_redis_quota() -> None:
    shared_redis = _FakeSharedRedis()

    def ok(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "hi"}))

    with gateway(ok) as (client_a, store, _):
        # Simulate two separate worker limiters backed by shared Redis.
        worker1_limiter = RedisRateLimiter(shared_redis, timeout_seconds=1.0, fail_mode="open")  # type: ignore[arg-type]
        worker2_limiter = RedisRateLimiter(shared_redis, timeout_seconds=1.0, fail_mode="open")  # type: ignore[arg-type]
        client_a.app.state.rate_limiter = worker1_limiter

        team_id = uuid.uuid4()
        key1, p1 = generate_key()
        key2, p2 = generate_key()
        store.keys[p1] = KeyRecord(uuid.uuid4(), hash_key(key1, PEPPER), True, team_id, True, rpm=3)
        store.keys[p2] = KeyRecord(uuid.uuid4(), hash_key(key2, PEPPER), True, team_id, True, rpm=3)

        # Call 1 on key1 via worker1, call 2 on key2 via worker2, call 3 on key1 -> allowed (3/3).
        assert (
            client_a.post(
                "/v1/chat/completions",
                json={"model": "m-openai", "messages": [{"role": "user", "content": "1"}]},
                headers={"Authorization": f"Bearer {key1}"},
            ).status_code
            == 200
        )
        client_a.app.state.rate_limiter = worker2_limiter
        assert (
            client_a.post(
                "/v1/chat/completions",
                json={"model": "m-openai", "messages": [{"role": "user", "content": "2"}]},
                headers={"Authorization": f"Bearer {key2}"},
            ).status_code
            == 200
        )
        client_a.app.state.rate_limiter = worker1_limiter
        r3 = client_a.post(
            "/v1/chat/completions",
            json={"model": "m-openai", "messages": [{"role": "user", "content": "3"}]},
            headers={"Authorization": f"Bearer {key1}"},
        )
        assert r3.status_code == 200
        assert r3.headers["x-ratelimit-remaining"] == "0"

        # 4th request using key2 hits the shared team limit -> 429!
        client_a.app.state.rate_limiter = worker2_limiter
        r4 = client_a.post(
            "/v1/chat/completions",
            json={"model": "m-openai", "messages": [{"role": "user", "content": "4"}]},
            headers={"Authorization": f"Bearer {key2}"},
        )
        assert r4.status_code == 429
        assert r4.json()["error"]["code"] == "rate_limit_exceeded"
        assert int(r4.headers["retry-after"]) >= 1


def test_sec04_create_team_key_enforces_active_key_cap(user_store: MemoryUserStore) -> None:
    team_id = uuid.uuid4()

    class Res:
        def __init__(self, val: Any) -> None:
            self._val = val

        def mappings(self) -> "Res":
            return self

        def one_or_none(self) -> Any:
            return self._val

    class FakeConn:
        async def __aenter__(self) -> "FakeConn":
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Res:
            if "FROM teams" in str(query):
                return Res({"id": team_id, "is_active": True})
            return Res(None)

        async def scalar(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            if "count" in str(query).lower():
                return 2
            return None

    class FakeEngine:
        def begin(self) -> FakeConn:
            return FakeConn()

    with gateway(max_active_keys_per_team=2) as (client, _, _):
        client.app.state.engine = FakeEngine()
        client.app.state.rate_limiter = MemoryRateLimiter()
        asyncio.run(
            user_store.create_user(
                "u@teama.io", "U", hash_password("Password123!"), "team_user", team_id
            )
        )
        tok = client.post(
            "/api/auth/login", json={"email": "u@teama.io", "password": "Password123!"}
        ).json()["access_token"]

        resp = client.post(
            f"/admin/v1/teams/{team_id}/keys",
            json={"name": "extra-key"},
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert resp.status_code == 429
        assert resp.json()["error"]["code"] == "api_key_limit_reached"


def test_sec04_mcp_endpoint_enforces_rate_limit_for_jwt_and_api_key(
    user_store: MemoryUserStore,
) -> None:
    with gateway(mcp_rpm=2) as (client, store, _):
        client.app.state.rate_limiter = MemoryRateLimiter()
        asyncio.run(
            user_store.create_user(
                "admin@tomato.ai", "Admin", hash_password("StrongPass123!"), "admin"
            )
        )
        tok = client.post(
            "/api/auth/login", json={"email": "admin@tomato.ai", "password": "StrongPass123!"}
        ).json()["access_token"]
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}

        assert (
            client.post("/mcp", json=body, headers={"Authorization": f"Bearer {tok}"}).status_code
            == 200
        )
        assert (
            client.post("/mcp", json=body, headers={"Authorization": f"Bearer {tok}"}).status_code
            == 200
        )
        r3 = client.post("/mcp", json=body, headers={"Authorization": f"Bearer {tok}"})
        assert r3.status_code == 429
        assert r3.json()["error"]["code"] == "rate_limit_exceeded"
        assert int(r3.headers["retry-after"]) >= 1

        # Team API key on MCP also obeys rate limits across keys for the team.
        team_id = uuid.uuid4()
        key, prefix = generate_key()
        store.keys[prefix] = KeyRecord(
            uuid.uuid4(), hash_key(key, PEPPER), True, team_id, True, rpm=1
        )
        assert (
            client.post("/mcp", json=body, headers={"Authorization": f"Bearer {key}"}).status_code
            == 200
        )
        k2 = client.post("/mcp", json=body, headers={"Authorization": f"Bearer {key}"})
        assert k2.status_code == 429
        assert json.loads(k2.text)["error"]["code"] == "rate_limit_exceeded"


async def test_sec04_is_blocked_respects_fail_mode_closed() -> None:
    class BrokenRedis:
        async def eval(self, *args: Any, **kwargs: Any) -> Any:
            raise ConnectionError("redis unreachable")

    closed = RedisRateLimiter(BrokenRedis(), timeout_seconds=0.5, fail_mode="closed")  # type: ignore[arg-type]
    with pytest.raises(Exception) as exc:
        await closed.is_blocked("login_fail:1.2.3.4:u@t.io", limit=5, window_seconds=300)
    assert getattr(exc.value, "status", None) == 503
