"""End-to-end product workflow test: auth -> team -> budget -> chat -> fallback -> usage."""

import uuid
from decimal import Decimal

import httpx2
from fakes import MemoryLedger
from test_m1 import chat, completion, gateway

from gateway.control_auth import MemoryUserStore
from gateway.ratelimit import MemoryRateLimiter

CATALOG = {
    "openai": {"m-openai": {"input_inr_per_mtok": "10", "output_inr_per_mtok": "20"}},
    "groq": {"m-groq": {"input_inr_per_mtok": "5", "output_inr_per_mtok": "10"}},
}
FALLBACK = {"m-openai": {"groq": {"model": "m-groq", "tools": False}}}


def test_end_to_end_gateway_fallback_rate_limit_and_usage(
    ledger: MemoryLedger, user_store: MemoryUserStore
) -> None:
    calls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.url.host)
        if request.url.host == "openai.invalid":
            return httpx2.Response(503)
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "ok"}))

    with gateway(
        handler,
        fallback_models=FALLBACK,
        route_catalog=CATALOG,
        admin_bootstrap_token="e2e-bootstrap-token-123456",
    ) as (client, store, _):
        client.app.state.rate_limiter = MemoryRateLimiter()
        # 1. Admin bootstraps account
        boot = client.post(
            "/api/auth/bootstrap",
            json={
                "email": "lead@tomato.ai",
                "name": "Lead",
                "password": "Password123!",
                "bootstrap_token": "e2e-bootstrap-token-123456",
            },
        )
        assert boot.status_code == 200
        token = boot.json()["access_token"]
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 200 and me.json()["role"] == "admin"

        # 2. Provision team with RPM + INR budget
        api_key = store.add(rpm=5, budget_inr=Decimal("50.0"))
        team_id = store.keys[api_key.split("_")[1]].team_id
        ledger.set_team_budget(team_id, budget_inr=Decimal("50.0"))

        # 3. Call /v1/chat/completions; primary fails 503, falls back to groq
        resp = chat(client, api_key)
        assert resp.status_code == 200
        assert calls == ["openai.invalid", "openai.invalid", "groq.invalid"]

        # 4. Usage endpoint reflects recorded tokens and cost
        usage = client.get("/v1/usage", headers={"Authorization": f"Bearer {api_key}"})
        assert usage.status_code == 200
        summary = usage.json()
        assert summary["total_requests"] == 1
        assert summary["succeeded_requests"] == 1
        assert summary["total_tokens"] == 5
        assert Decimal(summary["total_cost_inr"]) > 0
        by_provider = {b["provider"]: b for b in summary["breakdown"]}
        assert by_provider["openai"]["requests"] == 2
        assert by_provider["groq"]["requests"] == 1
        assert by_provider["groq"]["total_tokens"] == 5

        # 5. Audit log recorded bootstrap
        audits = client.get("/admin/v1/audit-logs", headers={"Authorization": f"Bearer {token}"})
        assert audits.status_code == 200
        assert any(a["action"] == "user.bootstrap" for a in audits.json())
        assert isinstance(uuid.UUID(summary["team_id"]), uuid.UUID)
