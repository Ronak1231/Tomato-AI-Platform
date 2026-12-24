"""Unit tests for Hindi PII detection, MCP server, A/B routing, and shadow traffic."""

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx2
from fastapi.testclient import TestClient
from openai import AsyncOpenAI
from test_m1 import completion

from gateway.auth import generate_key, hash_key
from gateway.config import Settings
from gateway.control_auth import MemoryUserStore, hash_password
from gateway.db import KeyRecord
from gateway.experiments import MemoryExperimentStore
from gateway.guardrails import redact_pii
from gateway.main import create_app
from gateway.mcp_server import McpPrincipal, handle_mcp_payload, resolve_window
from gateway.providers import GroqProvider, Provider


class FakeMcpStore:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.team_a = uuid.uuid4()
        self.team_b = uuid.uuid4()

    async def top_spending_team(
        self, *, start_utc: datetime, end_utc: datetime, team_scope: uuid.UUID | None
    ) -> dict[str, Any]:
        self.calls.append({"tool": "top", "start": start_utc, "end": end_utc, "scope": team_scope})
        rows = await self.team_spend_summary(
            start_utc=start_utc, end_utc=end_utc, team_scope=team_scope
        )
        winner = rows[0]
        return {
            "winner": winner,
            "leaderboard": rows,
            "summary": f"{winner['team_name']} spent the most at INR {winner['spend_inr']}.",
        }

    async def team_spend_summary(
        self, *, start_utc: datetime, end_utc: datetime, team_scope: uuid.UUID | None
    ) -> list[dict[str, Any]]:
        data = [
            {
                "team_id": str(self.team_a),
                "team_name": "Checkout",
                "slug": "checkout",
                "spend_inr": "142.5000",
                "total_tokens": 50000,
                "requests": 32,
                "budget_inr": "500.00",
                "remaining_inr": "357.5000",
            },
            {
                "team_id": str(self.team_b),
                "team_name": "Search",
                "slug": "search",
                "spend_inr": "38.2500",
                "total_tokens": 12000,
                "requests": 10,
                "budget_inr": "200.00",
                "remaining_inr": "161.7500",
            },
        ]
        if team_scope is not None:
            return [r for r in data if r["team_id"] == str(team_scope)]
        return data

    async def provider_usage_breakdown(
        self, *, start_utc: datetime, end_utc: datetime, team_scope: uuid.UUID | None
    ) -> list[dict[str, Any]]:
        return [
            {
                "provider": "groq",
                "model": "openai/gpt-oss-20b",
                "attempts": 42,
                "failures": 1,
                "total_tokens": 62000,
                "cost_inr": "180.7500",
            }
        ]


def _settings(**extra: Any) -> Settings:
    return Settings(
        _env_file=None,
        postgres_password="pg",
        redis_password="rd",
        dependency_timeout_seconds=0.05,
        api_key_pepper="unit-test-pepper-at-least-32-characters-long",
        admin_jwt_secret="unit-test-jwt-secret-at-least-32-characters",
        openai_api_key="sk-test-openai",
        openai_models="gpt-4o-mini",
        groq_api_key="gsk-test-groq",
        groq_models="llama-3.1-8b-instant",
        **extra,
    )


def _setup_team_and_user(
    monkeypatch: Any,
    app: Any,
    team_id: uuid.UUID,
    slug: str,
    raw_key: str,
    prefix: str,
    settings: Settings,
) -> KeyRecord:
    key = KeyRecord(
        key_id=uuid.uuid4(),
        key_hash=hash_key(raw_key, settings.api_key_pepper.get_secret_value()),  # type: ignore[union-attr]
        key_active=True,
        team_id=team_id,
        team_active=True,
        team_name=slug.title(),
        team_slug=slug,
    )

    class _FakeTeamStore:
        async def find_key(self, lookup_prefix: str) -> KeyRecord | None:
            return key if lookup_prefix == prefix else None

        async def touch_key(self, key_id: uuid.UUID) -> None:
            return None

    app.state.store = _FakeTeamStore()
    return key


def test_hindi_and_hinglish_pii_redaction_with_false_positive_guard() -> None:
    text = (
        "नमस्ते, मेरा नाम राहुल शर्मा है। मेरा आधार १२३४ ५६७८ ९०१२ और फ़ोन +९१ ९८७६५ ४३२१० है। "
        "मेरा पता सेक्टर 14 गुरुग्राम, पिन कोड 122001 है। "
        "Also mera naam Priya Verma hai aur email priya@example.com."
    )
    redacted, kinds = redact_pii(text)
    assert "राहुल शर्मा" not in redacted
    assert "Priya Verma" not in redacted
    assert "१२३४ ५६७८ ९०१२" not in redacted
    assert "९८७६५ ४३२१०" not in redacted
    assert "सेक्टर 14 गुरुग्राम" not in redacted
    assert "priya@example.com" not in redacted
    assert "[NAME_REDACTED]" in redacted
    assert "[AADHAAR_REDACTED]" in redacted
    assert "[PHONE_REDACTED]" in redacted
    assert "[ADDRESS_REDACTED]" in redacted
    assert "[EMAIL_REDACTED]" in redacted
    assert {"name", "aadhaar", "phone", "address", "email"}.issubset(set(kinds))

    # Normal Hindi customer support prose without PII must not be falsely redacted.
    safe_hindi = "मेरा ऑर्डर समय पर नहीं आया और खाना ठंडा था। कृपया मदद करें।"
    safe_redacted, safe_kinds = redact_pii(safe_hindi)
    assert safe_redacted == safe_hindi
    assert safe_kinds == []


def test_mcp_server_answers_yesterday_top_spender_and_enforces_rbac() -> None:
    store = FakeMcpStore()
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    start_ist, end_ist, _ = resolve_window("yesterday", "Asia/Kolkata", now_utc=now)
    # 2026-12-22 00:00 IST is 2026-12-21 18:30 UTC
    assert start_ist == datetime(2026, 12, 21, 18, 30, tzinfo=UTC)
    assert end_ist == datetime(2026, 12, 22, 18, 30, tzinfo=UTC)

    admin_principal = McpPrincipal(role="admin", team_id=None, actor="admin@tomato.ai")
    init = asyncio.run(
        handle_mcp_payload(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize"}, store, admin_principal
        )
    )
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "tomato-ai-mcp"

    listed = asyncio.run(
        handle_mcp_payload(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, store, admin_principal
        )
    )
    assert listed is not None
    tool_names = {t["name"] for t in listed["result"]["tools"]}
    assert {"top_spending_team", "team_spend_summary", "provider_usage_breakdown"} <= tool_names

    top_resp = asyncio.run(
        handle_mcp_payload(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "top_spending_team",
                    "arguments": {"period": "yesterday", "timezone": "Asia/Kolkata"},
                },
            },
            store,
            admin_principal,
            now_utc=now,
        )
    )
    assert top_resp is not None
    assert top_resp["result"]["isError"] is False
    assert "Checkout" in top_resp["result"]["content"][0]["text"]
    assert top_resp["result"]["structuredContent"]["winner"]["spend_inr"] == "142.5000"

    # Team user cannot query another team via MCP.
    team_user = McpPrincipal(role="team_user", team_id=store.team_b, actor="user@search.ai")
    forbidden = asyncio.run(
        handle_mcp_payload(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "team_spend_summary",
                    "arguments": {"team_id": str(store.team_a)},
                },
            },
            store,
            team_user,
        )
    )
    assert forbidden is not None
    assert forbidden["result"]["isError"] is True
    assert "Cannot query another team" in forbidden["result"]["content"][0]["text"]


def test_mcp_http_endpoint_requires_auth_and_works_with_admin_jwt(
    user_store: MemoryUserStore,
) -> None:
    settings = _settings()
    app = create_app(settings)
    mcp_store = FakeMcpStore()

    async def seed() -> None:
        await user_store.create_user(
            "admin@tomato.ai", "Admin", hash_password("StrongPass123!"), "admin"
        )

    asyncio.run(seed())

    with TestClient(app) as client:
        app.state.mcp_store = mcp_store
        unauth = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert unauth.status_code == 401

        tok = client.post(
            "/api/auth/login",
            json={"email": "admin@tomato.ai", "password": "StrongPass123!"},
        ).json()["access_token"]

        res = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {tok}"},
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "top_spending_team", "arguments": {"period": "yesterday"}},
            },
        )
        assert res.status_code == 200
        assert res.json()["result"]["structuredContent"]["winner"]["team_name"] == "Checkout"


def test_ab_routing_splits_traffic_records_metrics_and_shadow_traffic_runs_async(
    monkeypatch: Any,
    user_store: MemoryUserStore,
    experiment_store: MemoryExperimentStore,
) -> None:
    settings = _settings()
    app = create_app(settings)
    team_id = uuid.uuid4()
    team_key, team_prefix = generate_key()

    async def seed() -> None:
        await user_store.create_user(
            "admin@tomato.ai", "Admin", hash_password("StrongPass123!"), "admin"
        )
        await user_store.create_user(
            "other@tomato.ai",
            "Other",
            hash_password("StrongPass123!"),
            "team_user",
            team_id=uuid.uuid4(),
        )

    asyncio.run(seed())

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content.decode())
        host = request.url.host
        if "groq" in host:
            payload = completion({"role": "assistant", "content": "Hello from Groq candidate!"})
        else:
            payload = completion({"role": "assistant", "content": "Hello from OpenAI primary!"})
        payload["model"] = body["model"]
        return httpx2.Response(200, json=payload)

    transport = httpx2.MockTransport(handler)
    with TestClient(app) as client:
        _setup_team_and_user(monkeypatch, app, team_id, "abteam", team_key, team_prefix, settings)
        openai_client = AsyncOpenAI(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
            http_client=httpx2.AsyncClient(transport=transport),
        )
        groq_client = AsyncOpenAI(
            api_key="gsk-test",
            base_url="https://api.groq.com/openai/v1",
            http_client=httpx2.AsyncClient(transport=transport),
        )
        app.state.providers._providers = {
            "openai": Provider("openai", openai_client, ["gpt-4o-mini"]),
            "groq": GroqProvider("groq", groq_client, ["llama-3.1-8b-instant"]),
        }

        admin_tok = client.post(
            "/api/auth/login",
            json={"email": "admin@tomato.ai", "password": "StrongPass123!"},
        ).json()["access_token"]
        other_tok = client.post(
            "/api/auth/login",
            json={"email": "other@tomato.ai", "password": "StrongPass123!"},
        ).json()["access_token"]

        # Create 100% B experiment first -> routes "auto" to groq/llama-3.1-8b-instant
        created = client.post(
            "/admin/v1/experiments",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "name": "gpt4o vs llama",
                "team_id": str(team_id),
                "variant_a_provider": "openai",
                "variant_a_model": "gpt-4o-mini",
                "variant_b_provider": "groq",
                "variant_b_model": "llama-3.1-8b-instant",
                "traffic_b_pct": 100,
            },
        )
        assert created.status_code == 201
        exp_id = created.json()["id"]

        # Cross-team user cannot read or stop another team's experiment
        assert (
            client.get(
                f"/admin/v1/experiments/{exp_id}/metrics",
                headers={"Authorization": f"Bearer {other_tok}"},
            ).status_code
            == 403
        )

        # Call gateway with model="auto" -> Variant B
        r1 = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {team_key}", "X-Tomato-Session": "sess-1"},
            json={"model": "auto", "messages": [{"role": "user", "content": "Hi"}]},
        )
        assert r1.status_code == 200, r1.text
        assert r1.headers.get("X-Tomato-AB-Variant") == "B"
        assert r1.json()["model"] == "llama-3.1-8b-instant"

        # Promote Variant A -> stops experiment and clears A/B override
        promo = client.post(
            f"/admin/v1/experiments/{exp_id}/promote",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"winner": "A"},
        )
        assert promo.status_code == 200
        assert promo.json()["is_active"] is False
        assert promo.json()["winner_variant"] == "A"
        assert promo.json()["metrics"]["variant_b"]["requests"] == 1

        # Enable Shadow Traffic: primary OpenAI gpt-4o-mini shadowed to Groq llama-3.1-8b-instant
        sh_cfg = client.put(
            "/admin/v1/shadow",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "team_id": str(team_id),
                "is_enabled": True,
                "sample_rate_pct": 100,
                "candidate_provider": "groq",
                "candidate_model": "llama-3.1-8b-instant",
            },
        )
        assert sh_cfg.status_code == 200

        r2 = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {team_key}"},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Shadow me"}]},
        )
        assert r2.status_code == 200
        assert r2.json()["model"] == "gpt-4o-mini"

        # Give background task a moment (and drain via report)
        for _ in range(20):
            if experiment_store.shadow_results:
                break
            import time

            time.sleep(0.02)

        report = client.get(
            f"/admin/v1/shadow/report?team_id={team_id}",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert report.status_code == 200
        rep = report.json()
        assert rep["total_runs"] == 1
        assert rep["candidate_success_rate"] == 1.0
        assert rep["comparisons"][0]["candidate_provider"] == "groq"
        assert rep["comparisons"][0]["similarity_score"] > 0.3


def test_unhandled_error_preserves_cors_headers(
    user_store: MemoryUserStore,
    experiment_store: MemoryExperimentStore,
) -> None:
    origin = "https://tomato-ai-platform-chi.vercel.app"
    settings = _settings(cors_origins=origin)
    app = create_app(settings)

    async def seed() -> None:
        await user_store.create_user(
            "admin@tomato.ai", "Admin", hash_password("StrongPass123!"), "admin"
        )

    asyncio.run(seed())

    async def boom(**_kwargs: Any) -> Any:
        raise RuntimeError("simulated db schema failure")

    with TestClient(app, raise_server_exceptions=False) as client:
        tok = client.post(
            "/api/auth/login",
            json={"email": "admin@tomato.ai", "password": "StrongPass123!"},
        ).json()["access_token"]
        app.state.experiment_store.list_experiments = boom  # type: ignore[method-assign]
        res = client.get(
            "/admin/v1/experiments",
            headers={"Authorization": f"Bearer {tok}", "Origin": origin},
        )
        assert res.status_code == 500
        assert res.headers.get("access-control-allow-origin") == origin
        assert res.json()["error"]["code"] == "internal_error"
