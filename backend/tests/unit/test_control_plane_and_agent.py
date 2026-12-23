"""Unit tests for M6 tracing, M7 prompts/evals, M8 control-plane auth/RBAC, and M9 refund agent."""

import json
import uuid
from typing import Any

import httpx2
import pytest
from test_m1 import chat, completion, gateway, make_settings

from gateway.control_auth import (
    MemoryUserStore,
    decode_token,
    hash_password,
    issue_token,
    resolve_team_scope,
    verify_password,
)
from gateway.errors import ApiError
from gateway.prompts import extract_variables, render_template, score_output
from gateway.refund_agent import SEED_ORDERS, RefundResolveRequest, run_refund_agent
from gateway.tracing import TraceProcessor, percentile


def test_password_hashing_and_jwt_roundtrip() -> None:
    encoded = hash_password("correct-horse-battery")
    assert encoded.startswith("scrypt$")
    assert verify_password("correct-horse-battery", encoded)
    assert not verify_password("wrong-password", encoded)

    settings = make_settings()
    uid = uuid.uuid4()
    tid = uuid.uuid4()
    tok = issue_token(settings, uid, "admin@tomato.ai", "admin", tid, ttl_seconds=60)
    payload = decode_token(settings, tok)
    assert payload["sub"] == str(uid)
    assert payload["role"] == "admin"

    expired = issue_token(settings, uid, "admin@tomato.ai", "admin", tid, ttl_seconds=-10)
    with pytest.raises(ApiError) as err:
        decode_token(settings, expired)
    assert err.value.code == "session_expired"


def test_auth_bootstrap_login_and_rbac_enforcement(user_store: MemoryUserStore) -> None:
    with gateway(admin_bootstrap_token="bootstrap-secret-token-123456") as (client, _, _):
        assert client.get("/api/auth/status").json() == {
            "needs_bootstrap": True,
            "bootstrap_enabled": True,
        }

        boot = client.post(
            "/api/auth/bootstrap",
            json={
                "email": "admin@tomato.ai",
                "name": "Admin",
                "password": "StrongPassword123!",
                "bootstrap_token": "bootstrap-secret-token-123456",
            },
        )
        assert boot.status_code == 200
        admin_token = boot.json()["access_token"]
        assert client.get("/api/auth/status").json() == {
            "needs_bootstrap": False,
            "bootstrap_enabled": True,
        }

        # Second bootstrap is rejected.
        second = client.post(
            "/api/auth/bootstrap",
            json={
                "email": "x@tomato.ai",
                "name": "X",
                "password": "StrongPassword123!",
                "bootstrap_token": "bootstrap-secret-token-123456",
            },
        )
        assert second.status_code == 409

        # Login succeeds with valid password and fails with wrong password.
        assert (
            client.post(
                "/api/auth/login",
                json={"email": "admin@tomato.ai", "password": "wrong"},
            ).status_code
            == 401
        )
        login_resp = client.post(
            "/api/auth/login",
            json={"email": "admin@tomato.ai", "password": "StrongPassword123!"},
        )
        assert login_resp.status_code == 200
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
        assert me.status_code == 200 and me.json()["role"] == "admin"

        # A team_user cannot access admin-only endpoints such as creating users or audit logs.
        team_id = uuid.uuid4()
        create_u = client.post(
            "/admin/v1/users",
            json={
                "email": "dev@team.ai",
                "name": "Dev",
                "password": "TeamPassword123!",
                "role": "team_user",
                "team_id": str(team_id),
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert create_u.status_code == 201
        team_login = client.post(
            "/api/auth/login",
            json={"email": "dev@team.ai", "password": "TeamPassword123!"},
        )
        team_token = team_login.json()["access_token"]
        assert (
            client.get(
                "/admin/v1/audit-logs", headers={"Authorization": f"Bearer {team_token}"}
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/admin/v1/teams",
                json={"name": "Rogue"},
                headers={"Authorization": f"Bearer {team_token}"},
            ).status_code
            == 403
        )


def test_team_scope_restricts_team_users() -> None:
    team_a = uuid.uuid4()
    team_b = uuid.uuid4()
    from gateway.control_auth import UserRecord

    team_user = UserRecord(uuid.uuid4(), "u@a.io", "U", "h", "team_user", team_a, True)
    admin = UserRecord(uuid.uuid4(), "a@a.io", "A", "h", "admin", None, True)
    assert resolve_team_scope(team_user, None) == team_a
    assert resolve_team_scope(team_user, team_a) == team_a
    with pytest.raises(ApiError):
        resolve_team_scope(team_user, team_b)
    assert resolve_team_scope(admin, team_b) == team_b


def test_prompt_rendering_scoring_and_percentiles() -> None:
    vars_found = extract_variables("Hello {{customer}}, order {{order_id}}", "System {{policy}}")
    assert vars_found == ["customer", "order_id", "policy"]
    rendered = render_template(
        "Hi {{customer}} #{{order_id}}", {"customer": "Aarav", "order_id": 1}
    )
    assert rendered == "Hi Aarav #1"

    assert score_output("Refund approved for ORD-1001", "refund approved") == (True, 1.0)
    assert score_output("completely unrelated", "refund approved")[0] is False

    assert percentile([10.0, 20.0, 30.0, 40.0, 100.0], 50) == 30.0
    assert percentile([10.0, 20.0, 30.0, 40.0, 100.0], 95) == 88.0


async def test_trace_processor_drains_events() -> None:
    import asyncio

    proc = TraceProcessor()
    proc.start()
    proc.enqueue({"request_id": "r1"})
    proc.enqueue({"request_id": "r2"})
    await asyncio.sleep(0.05)
    assert proc.processed_count == 2
    await proc.stop()


async def test_refund_agent_calls_only_tomato_gateway_with_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orders = {o["order_id"]: dict(o) for o in SEED_ORDERS}
    step = 0

    def provider_reply(request: httpx2.Request) -> httpx2.Response:
        nonlocal step
        step += 1
        body = json.loads(request.content)
        assert body["model"] == "m-openai"
        if step == 1:
            return httpx2.Response(
                200,
                json=completion(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_lookup",
                                "type": "function",
                                "function": {
                                    "name": "lookup_order",
                                    "arguments": '{"order_id": "ORD-1001"}',
                                },
                            }
                        ],
                    },
                    "tool_calls",
                ),
            )
        if step == 2:
            return httpx2.Response(
                200,
                json=completion(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_refund",
                                "type": "function",
                                "function": {
                                    "name": "issue_refund",
                                    "arguments": (
                                        '{"order_id": "ORD-1001", '
                                        '"refund_amount_inr": 649.0, '
                                        '"note": "Cold pizza delivery"}'
                                    ),
                                },
                            }
                        ],
                    },
                    "tool_calls",
                ),
            )
        return httpx2.Response(
            200,
            json=completion(
                {
                    "role": "assistant",
                    "content": "Refund of INR 649.00 issued for order ORD-1001.",
                }
            ),
        )

    async def fake_ensure(_engine: Any) -> None:
        return None

    async def fake_exec(
        _engine: Any, name: str, args: dict[str, Any], **_kwargs: Any
    ) -> dict[str, Any]:
        oid = args["order_id"]
        if name == "lookup_order":
            return {"order_id": oid, "amount_inr": float(orders[oid]["amount_inr"])}
        if name == "issue_refund":
            orders[oid]["status"] = "refunded"
            orders[oid]["resolution_note"] = f"Refunded INR {args['refund_amount_inr']}"
            return {"status": "refunded", "order_id": oid}
        return {}

    class FakeConn:
        async def __aenter__(self) -> "FakeConn":
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, *args: Any, **kwargs: Any) -> Any:
            class Res:
                def mappings(self) -> "Res":
                    return self

                def one_or_none(self) -> dict[str, Any]:
                    return orders["ORD-1001"]

            return Res()

    class FakeEngine:
        def connect(self) -> FakeConn:
            return FakeConn()

    monkeypatch.setattr("gateway.refund_agent.ensure_seed_orders", fake_ensure)
    monkeypatch.setattr("gateway.refund_agent.execute_refund_tool", fake_exec)

    with gateway(provider_reply) as (client, store, seen):
        key = store.add()
        # Sanity check provider list via /v1/chat/completions works too
        assert chat(client, key).status_code == 200
        seen.clear()
        step = 0
        result = await run_refund_agent(
            client.app,
            FakeEngine(),  # type: ignore[arg-type]
            RefundResolveRequest(
                order_id="ORD-1001",
                customer_message="Pizza arrived cold, please refund.",
                team_api_key=key,
                model="m-openai",
            ),
        )
    assert result["order_status"] == "refunded"
    assert len(result["tool_calls"]) == 2
    assert len(result["gateway_request_ids"]) == 3
    assert len(seen) == 3
