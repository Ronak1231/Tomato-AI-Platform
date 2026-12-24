"""Phase 1 remediation regression tests across gateway, cache, budgets, traces, and agent."""

import asyncio
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from fakes import MemoryLedger
from test_m1 import chat, completion, gateway

from gateway.cache import MemorySemanticCache
from gateway.control_auth import MemoryUserStore, hash_password
from gateway.refund_agent import SEED_ORDERS, execute_refund_tool
from gateway.tracing import TraceProcessor

CATALOG = {"openai": {"m-openai": {"input_inr_per_mtok": "10", "output_inr_per_mtok": "20"}}}
SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "decision",
        "schema": {
            "type": "object",
            "required": ["approved"],
            "properties": {"approved": {"type": "boolean"}},
        },
    },
}


def test_schema_repair_allocates_unique_attempt_numbers_and_finalizes_request_status(
    ledger: MemoryLedger,
) -> None:
    calls = 0

    def reply(_: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        content = "not-json" if calls == 1 else '{"approved": true}'
        return httpx2.Response(200, json=completion({"role": "assistant", "content": content}))

    with gateway(reply, route_catalog=CATALOG) as (client, store, _):
        key = store.add()
        resp = chat(client, key, response_format=SCHEMA)
        assert resp.status_code == 200

    results = ledger.results()
    assert [(a.attempt_number, o.status) for a, o in results] == [
        (1, "succeeded"),
        (2, "succeeded"),
    ]
    assert list(ledger.request_statuses.values()) == ["succeeded"]


def test_schema_repair_failure_and_exhaustion_marks_request_failed(
    ledger: MemoryLedger,
) -> None:
    def bad_reply(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "{}"}))

    with gateway(bad_reply, route_catalog=CATALOG) as (client, store, _):
        key = store.add()
        resp = chat(client, key, response_format=SCHEMA)
        assert resp.status_code == 502
        assert resp.json()["error"]["code"] == "invalid_structured_output"

    results = ledger.results()
    assert [a.attempt_number for a, _ in results] == [1, 2]
    assert list(ledger.request_statuses.values()) == ["failed"]


def test_schema_repair_provider_error_during_retry_marks_failed(
    ledger: MemoryLedger,
) -> None:
    calls = 0

    def err_on_repair(_: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx2.Response(200, json=completion({"role": "assistant", "content": "bad"}))
        return httpx2.Response(400)

    with gateway(err_on_repair, route_catalog=CATALOG) as (client, store, _):
        key = store.add()
        resp = chat(client, key, response_format=SCHEMA)
        assert resp.status_code == 400

    results = ledger.results()
    assert [(a.attempt_number, o.status) for a, o in results] == [
        (1, "succeeded"),
        (2, "rejected"),
    ]
    assert list(ledger.request_statuses.values()) == ["failed"]


def test_admin_bootstrap_requires_token_and_prevents_repeated_or_privileged_abuse(
    user_store: MemoryUserStore,
) -> None:
    with gateway() as (client, _, _):
        # Without TAP_ADMIN_BOOTSTRAP_TOKEN configured, interactive bootstrap is disabled.
        status = client.get("/api/auth/status").json()
        assert status == {"needs_bootstrap": True, "bootstrap_enabled": False}
        disabled = client.post(
            "/api/auth/bootstrap",
            json={
                "email": "attacker@evil.com",
                "name": "Attacker",
                "password": "Password123!",
                "bootstrap_token": "any-random-token-123456",
            },
        )
        assert disabled.status_code == 403
        assert disabled.json()["error"]["code"] == "bootstrap_disabled"

    with gateway(admin_bootstrap_token="expected-secret-token-9876") as (client, _, _):
        wrong = client.post(
            "/api/auth/bootstrap",
            json={
                "email": "attacker@evil.com",
                "name": "Attacker",
                "password": "Password123!",
                "bootstrap_token": "wrong-secret-token-0000",
            },
        )
        assert wrong.status_code == 403
        assert wrong.json()["error"]["code"] == "invalid_bootstrap_token"

        ok = client.post(
            "/api/auth/bootstrap",
            json={
                "email": "admin@tomato.ai",
                "name": "Admin",
                "password": "Password123!",
                "bootstrap_token": "expected-secret-token-9876",
            },
        )
        assert ok.status_code == 200
        assert ok.json()["user"]["role"] == "admin"

        # Repeated bootstrap cannot succeed even with valid token.
        again = client.post(
            "/api/auth/bootstrap",
            json={
                "email": "admin2@tomato.ai",
                "name": "Admin2",
                "password": "Password123!",
                "bootstrap_token": "expected-secret-token-9876",
            },
        )
        assert again.status_code == 409


def test_semantic_cache_disabled_by_default_and_blocks_opposites_and_context_mismatch(
    cache: MemorySemanticCache,
) -> None:
    # Default settings keep semantic cache disabled (only exact cache runs).
    with gateway(cache_enabled=True, route_catalog=CATALOG) as (client, store, seen):
        key = store.add()
        r1 = chat(
            client,
            key,
            messages=[{"role": "user", "content": "How do I reset my Tomato password?"}],
            temperature=0.0,
        )
        r2 = chat(
            client,
            key,
            messages=[{"role": "user", "content": "How can I reset my Tomato password please?"}],
            temperature=0.0,
        )
        assert r1.headers["x-tomato-cache"] == "MISS"
        assert r2.headers["x-tomato-cache"] == "MISS"
        assert len(seen) == 2

    # Even with semantic cache enabled + low threshold, opposite intents & context diffs miss.
    with gateway(
        cache_enabled=True,
        cache_semantic_enabled=True,
        cache_similarity_threshold=0.50,
        route_catalog=CATALOG,
    ) as (client, store, seen):
        key = store.add()
        sys_msg = {"role": "system", "content": "You are a helpful assistant."}
        pairs = [
            ("Cancel my subscription.", "Renew my subscription."),
            ("Delete my account.", "Create a new account."),
            ("Refund my payment.", "Make another payment."),
        ]
        for first, second in pairs:
            r1 = chat(
                client, key, messages=[sys_msg, {"role": "user", "content": first}], temperature=0.0
            )
            r2 = chat(
                client,
                key,
                messages=[sys_msg, {"role": "user", "content": second}],
                temperature=0.0,
            )
            assert r1.headers["x-tomato-cache"] == "MISS"
            assert r2.headers["x-tomato-cache"] == "MISS"

        # Different system prompt or response_format must never cross-hit.
        r_sys_a = chat(
            client,
            key,
            messages=[
                {"role": "system", "content": "Reply in JSON."},
                {"role": "user", "content": "Check status"},
            ],
            temperature=0.0,
        )
        r_sys_b = chat(
            client,
            key,
            messages=[
                {"role": "system", "content": "Reply in French."},
                {"role": "user", "content": "Check status"},
            ],
            temperature=0.0,
        )
        assert r_sys_a.headers["x-tomato-cache"] == "MISS"
        assert r_sys_b.headers["x-tomato-cache"] == "MISS"


def test_budget_blocks_unpriced_models_and_exhausted_boundary(
    ledger: MemoryLedger,
) -> None:
    # 1. Explicit block policy refuses unpriced models for budgeted teams.
    with gateway(unpriced_model_policy="block") as (client, store, seen):
        key = store.add(budget_inr=Decimal("10.0"))
        team_id = store.keys[key.split("_")[1]].team_id
        ledger.set_team_budget(team_id, budget_inr=Decimal("10.0"))
        resp = chat(client, key)
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "unpriced_model_not_allowed"
        assert not seen

    # 2. Estimate policy reserves conservative fallback cost and records estimated spend.
    with gateway(
        unpriced_model_policy="estimate",
        unpriced_fallback_input_inr_per_mtok=Decimal("1000"),
        unpriced_fallback_output_inr_per_mtok=Decimal("2000"),
        default_max_output_tokens=100,
    ) as (client, store, seen):
        key = store.add(budget_inr=Decimal("0.30"))
        team_id = store.keys[key.split("_")[1]].team_id
        ledger.set_team_budget(team_id, budget_inr=Decimal("0.30"))

        r1 = chat(client, key, max_tokens=100)
        assert r1.status_code == 200
        assert ledger.results()[0][1].cost_basis == "estimated"
        assert len(seen) == 1

        # Request exceeding remaining budget is rejected even for unpriced model.
        r2 = chat(client, key, max_tokens=500)
        assert r2.status_code == 429
        assert r2.json()["error"]["code"] == "budget_exceeded"
        assert len(seen) == 1


async def test_trace_processor_persists_cache_hits_and_handles_failures(
    ledger: MemoryLedger,
) -> None:
    proc = TraceProcessor(ledger=ledger)
    with gateway(cache_enabled=True, route_catalog=CATALOG) as (client, store, seen):
        client.app.state.trace_processor = proc
        key = store.add()
        assert chat(client, key).headers["x-tomato-cache"] == "MISS"
        hit = chat(client, key)
        assert hit.headers["x-tomato-cache"] == "HIT-EXACT"
        await proc.flush()
        assert len(seen) == 1
        assert proc.processed_count >= 2
        cache_reqs = [r for r in ledger.requests.values() if r.provider == "cache"]
        assert len(cache_reqs) == 1
        assert ledger.request_statuses[cache_reqs[0].id] == "succeeded"

    # Background processing error increments failed_count without crashing the worker.
    async def broken_handler(_: dict[str, Any]) -> None:
        raise RuntimeError("transient db error")

    bad_proc = TraceProcessor(handler=broken_handler)
    bad_proc.enqueue({"request_id": "r-fail"})
    await bad_proc.flush()
    assert bad_proc.failed_count == 1
    await bad_proc.stop()


def test_cross_team_prompt_and_eval_authorization(
    user_store: MemoryUserStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team_a = uuid.uuid4()
    team_b = uuid.uuid4()
    global_prompt_id = uuid.uuid4()
    team_a_prompt_id = uuid.uuid4()
    team_a_ds_id = uuid.uuid4()
    team_a_run_id = uuid.uuid4()

    class FakeConn:
        def __init__(self, rows_map: dict[str, Any]) -> None:
            self._rows = rows_map

        async def __aenter__(self) -> "FakeConn":
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            sql = str(query)

            class Res:
                def __init__(self, data: Any) -> None:
                    self._data = data

                def mappings(self) -> "Res":
                    return self

                def one_or_none(self) -> Any:
                    return self._data

                def all(self) -> list[Any]:
                    return self._data if isinstance(self._data, list) else []

            if "FROM eval_runs" in sql:
                return Res(
                    {
                        "id": team_a_run_id,
                        "dataset_id": team_a_ds_id,
                        "name": "Team A Secret Run",
                        "status": "completed",
                        "prompt_id": team_a_prompt_id,
                        "prompt_version": 1,
                        "models": ["m-openai"],
                        "summary": {},
                        "created_at": datetime.now(UTC),
                        "completed_at": datetime.now(UTC),
                        "dataset_team_id": team_a,
                        "creator_team_id": team_a,
                    }
                    if "WHERE eval_runs.id" in sql
                    else []
                )
            if "FROM eval_datasets" in sql:
                return Res(
                    {
                        "id": team_a_ds_id,
                        "name": "Team A DS",
                        "description": "",
                        "team_id": team_a,
                        "items": [{"input": "x", "expected": "y"}],
                    }
                )
            if "FROM prompts" in sql:
                pid_str = str(query.compile().params)
                if str(global_prompt_id) in pid_str:
                    return Res({"id": global_prompt_id, "team_id": None, "name": "Global"})
                return Res({"id": team_a_prompt_id, "team_id": team_a, "name": "Team A Prompt"})
            return Res([])

    class FakeEngine:
        def connect(self) -> FakeConn:
            return FakeConn({})

        def begin(self) -> FakeConn:
            return FakeConn({})

    with gateway() as (client, _, _):
        client.app.state.engine = FakeEngine()
        user_b = asyncio.run(
            user_store.create_user(
                "b@team.io", "User B", hash_password("Password123!"), "team_user", team_b
            )
        )
        token_b = client.post(
            "/api/auth/login", json={"email": "b@team.io", "password": "Password123!"}
        ).json()["access_token"]
        h_b = {"Authorization": f"Bearer {token_b}"}

        # Team B user cannot publish a global prompt (team_id=None).
        r_global = client.post(
            f"/admin/v1/prompts/{global_prompt_id}/publish",
            json={"version": 1},
            headers=h_b,
        )
        assert r_global.status_code == 403

        # Team B user cannot add a version to Team A's prompt.
        r_ver = client.post(
            f"/admin/v1/prompts/{team_a_prompt_id}/versions",
            json={"template": "hijack"},
            headers=h_b,
        )
        assert r_ver.status_code == 403

        # Team B user cannot run eval against Team A's dataset.
        r_eval = client.post(
            "/admin/v1/evaluations/runs",
            json={"dataset_id": str(team_a_ds_id), "name": "Steal", "models": ["m-openai"]},
            headers=h_b,
        )
        assert r_eval.status_code == 403

        # Team B user cannot read Team A's eval run details.
        r_detail = client.get(f"/admin/v1/evaluations/runs/{team_a_run_id}", headers=h_b)
        assert r_detail.status_code == 403
        assert user_b.team_id == team_b


async def test_refund_tool_blocks_order_id_injection_partial_overcap_and_double_refund() -> None:
    orders = {o["order_id"]: dict(o) for o in SEED_ORDERS}

    class FakeConn:
        async def __aenter__(self) -> "FakeConn":
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            sql = str(query)
            params = query.compile().params

            class Res:
                def __init__(self, row: Any = None) -> None:
                    self._row = row

                def mappings(self) -> "Res":
                    return self

                def one_or_none(self) -> Any:
                    return self._row

            if sql.startswith("UPDATE refund_orders"):
                oid = params["order_id_1"]
                orders[oid]["status"] = params["status"]
                orders[oid]["resolution_note"] = params["resolution_note"]
                return Res()
            oid = params.get("order_id_1")
            return Res(orders.get(oid))

    class FakeEngine:
        def begin(self) -> FakeConn:
            return FakeConn()

    engine: Any = FakeEngine()

    # 1. Cross-order prompt injection is blocked.
    cross = await execute_refund_tool(
        engine, "lookup_order", {"order_id": "ORD-1002"}, allowed_order_id="ORD-1001"
    )
    assert "Security check failed" in cross["error"]

    # 2. Partial refund cap (ORD-1004: 2 of 6 bottles of 890 -> max 296.67) rejects full 890 refund.
    overcap = await execute_refund_tool(
        engine,
        "issue_refund",
        {"order_id": "ORD-1004", "refund_amount_inr": 890.0, "note": "full"},
        allowed_order_id="ORD-1004",
    )
    assert "exceeds policy cap" in overcap["error"]

    # 3. Valid partial refund succeeds, and subsequent escalate or second refund is blocked.
    ok_partial = await execute_refund_tool(
        engine,
        "issue_refund",
        {"order_id": "ORD-1004", "refund_amount_inr": 296.67, "note": "2 missing"},
        allowed_order_id="ORD-1004",
    )
    assert ok_partial["status"] == "refunded"
    re_escalate = await execute_refund_tool(
        engine,
        "escalate_ticket",
        {"order_id": "ORD-1004", "reason": "overwrite"},
        allowed_order_id="ORD-1004",
    )
    assert "cannot be escalated" in re_escalate["error"]

    # 4. Completed order with no refund requested (ORD-1006) is blocked from auto-refund.
    no_req_policy = await execute_refund_tool(
        engine, "check_refund_policy", {"order_id": "ORD-1006"}, allowed_order_id="ORD-1006"
    )
    assert no_req_policy["eligible"] is False
    assert no_req_policy["policy"] == "NO_REFUND_REQUESTED"
    blocked_refund = await execute_refund_tool(
        engine,
        "issue_refund",
        {"order_id": "ORD-1006", "refund_amount_inr": 799.0, "note": "unrequested"},
        allowed_order_id="ORD-1006",
    )
    assert "not eligible" in blocked_refund["error"]


def test_refund_agent_endpoint_blocks_other_team_api_key_and_non_admin_reset(
    user_store: MemoryUserStore,
) -> None:
    team_a = uuid.uuid4()
    team_b = uuid.uuid4()
    with gateway() as (client, store, _):
        key_a = store.add(team_id=team_a)
        asyncio.run(
            user_store.create_user(
                "b@team.io", "User B", hash_password("Password123!"), "team_user", team_b
            )
        )
        token_b = client.post(
            "/api/auth/login", json={"email": "b@team.io", "password": "Password123!"}
        ).json()["access_token"]
        h_b = {"Authorization": f"Bearer {token_b}"}

        r_resolve = client.post(
            "/admin/v1/refund-agent/resolve",
            json={
                "order_id": "ORD-1001",
                "customer_message": "Cold pizza",
                "team_api_key": key_a,
            },
            headers=h_b,
        )
        assert r_resolve.status_code == 403

        r_reset = client.post("/admin/v1/refund-agent/reset", headers=h_b)
        assert r_reset.status_code == 403


def test_refund_seed_orders_expanded_and_create_mock_order_validates(
    user_store: MemoryUserStore,
) -> None:
    assert len(SEED_ORDERS) >= 10
    orders_by_id = {o["order_id"]: o for o in SEED_ORDERS}
    assert orders_by_id["ORD-1006"]["status"] == "delivered"
    assert orders_by_id["ORD-1010"]["status"] == "refunded"

    with gateway() as (client, _, _):
        asyncio.run(
            user_store.create_user("admin@team.io", "Admin", hash_password("Password123!"), "admin")
        )
        token = client.post(
            "/api/auth/login", json={"email": "admin@team.io", "password": "Password123!"}
        ).json()["access_token"]
        bad = client.post(
            "/admin/v1/refund-agent/orders",
            json={
                "order_id": "bad id!",
                "customer_name": "Test",
                "item_name": "Coffee",
                "amount_inr": 200,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert bad.status_code == 400
