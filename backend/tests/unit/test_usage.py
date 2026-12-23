"""The usage ledger on the request path. Providers are mocked and the ledger is in memory."""

import asyncio
import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import anyio
import httpx2
import pytest
from fakes import MemoryLedger
from openai.types.chat import ChatCompletion
from pydantic import ValidationError
from test_m1 import MAPPING, chat, chunk, completion, gateway, make_settings, stream_of
from test_stream_resilience import FakeStream, Scripted, executor

from gateway.db import KeyRecord
from gateway.disconnect import ClientDisconnected, run_until_disconnect
from gateway.execution import PrimedStream, ResilientExecutor
from gateway.resilience import CircuitBreakers
from gateway.usage import Outcome, Price, RequestRecorder, Tokens, budget_month, read_usage

CATALOG = {"openai": {"m-openai": {"input_inr_per_mtok": "5", "output_inr_per_mtok": "10"}}}
USAGE = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}


def ok(_: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json=completion({"role": "assistant", "content": "hi"}))


def test_a_completion_records_provider_tokens_and_cost(ledger: MemoryLedger) -> None:
    with gateway(route_catalog=CATALOG) as (client, store, _):
        assert chat(client, store.add()).status_code == 200
    [(attempt, outcome)] = ledger.results()
    assert (attempt.provider, attempt.model, attempt.attempt_number) == ("openai", "m-openai", 1)
    assert outcome.status == "succeeded" and outcome.tokens == Tokens(3, 2, 5)
    assert outcome.cost_inr == Decimal("0.000035") and outcome.cost_basis == "provider_usage"
    assert list(ledger.request_statuses.values()) == ["succeeded"]


def test_a_model_without_a_price_has_unknown_cost(ledger: MemoryLedger) -> None:
    with gateway() as (client, store, _):
        assert chat(client, store.add()).status_code == 200
    [(_, outcome)] = ledger.results()
    assert outcome.tokens == Tokens(3, 2, 5)
    assert outcome.cost_inr is None and outcome.cost_basis == "unknown"


def test_a_stream_asks_for_usage_and_hides_it(ledger: MemoryLedger) -> None:
    chunks = [
        chunk({"content": "hi"}) | {"usage": None},
        chunk({}) | {"choices": [], "usage": USAGE},
    ]
    with gateway(lambda _: stream_of(*chunks), route_catalog=CATALOG) as (client, store, seen):
        response = chat(client, store.add(), stream=True)
    assert json.loads(seen[0].content)["stream_options"] == {"include_usage": True}
    events = [e for e in response.text.split("\n\n") if e]
    assert len(events) == 2 and events[-1] == "data: [DONE]" and "usage" not in response.text
    [(_, outcome)] = ledger.results()
    assert outcome.status == "succeeded" and outcome.cost_inr == Decimal("0.000035")
    assert list(ledger.request_statuses.values()) == ["succeeded"]


def test_every_retry_and_fallback_is_recorded(ledger: MemoryLedger) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(503) if request.url.host == "openai.invalid" else ok(request)

    with gateway(reply, fallback_models=MAPPING) as (client, store, _):
        assert chat(client, store.add()).status_code == 200
    results = ledger.results()
    assert [(a.provider, a.attempt_number, o.status) for a, o in results] == [
        ("openai", 1, "failed"),
        ("openai", 2, "failed"),
        ("groq", 3, "succeeded"),
    ]
    # A server error may have been billed, so its cost is not claimed to be zero.
    assert results[0][1].cost_inr is None
    assert list(ledger.request_statuses.values()) == ["succeeded"]


def test_a_rejected_call_is_recorded_as_not_billed(ledger: MemoryLedger) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(429) if request.url.host == "openai.invalid" else ok(request)

    with gateway(reply, fallback_models=MAPPING) as (client, store, _):
        assert chat(client, store.add()).status_code == 200
    first = ledger.results()[0][1]
    assert (first.status, first.cost_inr, first.cost_basis) == ("rejected", 0, "not_billed")


def test_a_stream_that_fails_after_output_is_failed(ledger: MemoryLedger) -> None:
    def reply(_: httpx2.Request) -> httpx2.Response:
        text = f"data: {json.dumps(chunk({'content': 'a'}))}\n\ndata: {{broken\n\n"
        return httpx2.Response(200, text=text, headers={"content-type": "text/event-stream"})

    with gateway(reply, route_catalog=CATALOG) as (client, store, _):
        chat(client, store.add(), stream=True)
    [(_, outcome)] = ledger.results()
    assert outcome.status == "failed" and outcome.cost_inr is None
    assert list(ledger.request_statuses.values()) == ["failed"]


@pytest.mark.parametrize("operation", ["create_request", "reserve_attempt", "mark_dispatched"])
def test_no_provider_call_without_a_ledger_record(operation: str, ledger: MemoryLedger) -> None:
    ledger.fail_on = operation
    with gateway() as (client, store, seen):
        response = chat(client, store.add())
    assert response.status_code == 503 and not seen
    assert response.json()["error"]["code"] == "usage_store_unavailable"
    assert "ledger-host" not in response.text
    assert all(o.status == "released" for o in ledger.outcomes.values())


def test_a_failed_settlement_keeps_the_answer(ledger: MemoryLedger) -> None:
    ledger.fail_on = "finish_attempt"
    with gateway() as (client, store, _):
        assert chat(client, store.add()).status_code == 200
    assert list(ledger.statuses.values()) == ["dispatched"]


async def test_a_stream_closed_early_is_interrupted_once(ledger: MemoryLedger) -> None:
    key = KeyRecord(uuid.uuid4(), "h", True, uuid.uuid4(), True)
    recorder = RequestRecorder(ledger, make_settings(), key, "req-1", True)
    await recorder.start()
    provider = Scripted("a", FakeStream("one", "two"))
    stream = await executor().open_stream([(provider, "m-a")], {"messages": []}, "req-1", recorder)
    await stream.close()
    await stream.close()
    [(_, outcome)] = ledger.results()
    assert outcome.status == "interrupted" and outcome.cost_inr is None
    assert list(ledger.request_statuses.values()) == ["interrupted"]


def test_usage_is_also_read_from_the_groq_field() -> None:
    response = SimpleNamespace(usage=None, x_groq={"usage": USAGE})
    assert read_usage(response) == Tokens(3, 2, 5)


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": 3}, {"prompt_tokens": -1}])
def test_incomplete_usage_is_not_guessed(usage: Any) -> None:
    assert read_usage(SimpleNamespace(usage=usage)) is None


def test_costs_are_rounded_up() -> None:
    price = Price(Decimal("0.00000001"), Decimal(0))
    assert price.cost(1, 0) == Decimal("0.0000000001")


def test_the_budget_month_starts_at_midnight_in_india() -> None:
    assert budget_month(datetime(2026, 12, 31, 18, 29, tzinfo=UTC)) == date(2026, 12, 1)
    assert budget_month(datetime(2026, 12, 31, 18, 30, tzinfo=UTC)) == date(2027, 1, 1)


class SlowLedger(MemoryLedger):
    """Settlement waits until the test releases it."""

    def __init__(self) -> None:
        super().__init__()
        self.settling = asyncio.Event()
        self.release = asyncio.Event()

    async def finish_attempt(self, attempt_id: uuid.UUID, outcome: Outcome) -> bool:
        self.settling.set()
        await self.release.wait()
        return await super().finish_attempt(attempt_id, outcome)


class Answering:
    name = "a"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def complete(self, params: dict[str, Any], request_id: str) -> ChatCompletion:
        if self.fail:
            raise httpx2.ReadTimeout("slow")
        return ChatCompletion.model_validate(completion({"role": "assistant", "content": "hi"}))


async def recorder_for(ledger: MemoryLedger, **settings: Any) -> RequestRecorder:
    key = KeyRecord(uuid.uuid4(), "h", True, uuid.uuid4(), True)
    recorder = RequestRecorder(ledger, make_settings(**settings), key, "req-1", False)
    await recorder.start()
    return recorder


def complete(recorder: RequestRecorder, provider: Answering) -> Any:
    candidates: Any = [(provider, "m-a")]
    return ResilientExecutor(5, 10).complete(candidates, {"messages": []}, "req-1", recorder)


@pytest.mark.parametrize("fail", [False, True])
async def test_a_disconnect_during_settlement_keeps_the_write(fail: bool) -> None:
    ledger = SlowLedger()
    recorder = await recorder_for(ledger)

    async def receive() -> Any:
        await ledger.settling.wait()
        return {"type": "http.disconnect"}

    async def release() -> None:
        await ledger.settling.wait()
        await asyncio.sleep(0.05)
        ledger.release.set()

    releasing = asyncio.create_task(release())
    with pytest.raises(ClientDisconnected):
        await run_until_disconnect(receive, lambda: complete(recorder, Answering(fail)))
    await releasing
    [(_, outcome)] = ledger.results()
    assert outcome.status == ("failed" if fail else "succeeded")


async def test_repeated_cancellation_waits_for_the_write_and_then_cancels() -> None:
    ledger = SlowLedger()
    task = asyncio.create_task(complete(await recorder_for(ledger), Answering()))
    await ledger.settling.wait()
    for _ in range(2):
        task.cancel()
        await asyncio.sleep(0.01)
        assert not task.done()
    ledger.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    [(_, outcome)] = ledger.results()
    assert outcome.status == "succeeded" and outcome.tokens == Tokens(3, 2, 5)


async def test_an_anyio_cancellation_waits_for_the_write() -> None:
    ledger = SlowLedger()
    recorder = await recorder_for(ledger)
    async with anyio.create_task_group() as group:
        group.start_soon(complete, recorder, Answering())
        await ledger.settling.wait()
        group.cancel_scope.cancel()
        ledger.release.set()
    [(_, outcome)] = ledger.results()
    assert outcome.status == "succeeded"


async def test_a_hung_settlement_does_not_hold_the_request() -> None:
    ledger = SlowLedger()
    recorder = await recorder_for(ledger, dependency_timeout_seconds=0.05)
    result = await asyncio.wait_for(complete(recorder, Answering()), 2)
    assert result.choices
    assert list(ledger.statuses.values()) == ["dispatched"]


async def test_a_cancelled_stream_close_still_records(ledger: MemoryLedger) -> None:
    closing = asyncio.Event()

    class Stuck:
        async def close(self) -> None:
            closing.set()
            await asyncio.sleep(60)

    handle = await (await recorder_for(ledger)).begin("a", "m-a", 1)
    permit: Any = CircuitBreakers().get("a").acquire()
    stuck: Any = Stuck()
    first: Any = SimpleNamespace()
    stream = PrimedStream(stuck, stuck, first, permit, handle)
    task = asyncio.create_task(stream.close())
    await closing.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    [(_, outcome)] = ledger.results()
    assert outcome.status == "interrupted"


def test_usage_of_an_unusable_answer_is_kept(ledger: MemoryLedger) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "openai.invalid":
            return httpx2.Response(200, json=completion({}) | {"choices": []})
        return ok(request)

    with gateway(reply, fallback_models=MAPPING, route_catalog=CATALOG) as (client, store, _):
        assert chat(client, store.add()).status_code == 200
    first = ledger.results()[0][1]
    assert (first.status, first.cost_basis) == ("failed", "provider_usage")
    assert first.tokens == Tokens(3, 2, 5) and first.cost_inr == Decimal("0.000035")


def priced(price: str) -> dict[str, Any]:
    return {"openai": {"m": {"input_inr_per_mtok": price, "output_inr_per_mtok": price}}}


@pytest.mark.parametrize("price", ["0.000000001", "1000001", "-1", "NaN", "Infinity"])
def test_a_price_the_ledger_cannot_hold_is_refused(price: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(route_catalog=priced(price))


def test_the_price_limits_are_accepted_and_the_largest_cost_fits() -> None:
    make_settings(route_catalog=priced("0.00000001"))
    make_settings(route_catalog=priced("1000000"))
    largest = Price(Decimal(1_000_000), Decimal(1_000_000)).cost(10**9, 10**9)
    assert largest < Decimal(10) ** 10  # NUMERIC(20, 10)


def test_an_unbelievable_token_count_is_unknown() -> None:
    usage = {"prompt_tokens": 10**10, "completion_tokens": 1}
    assert read_usage(SimpleNamespace(usage=usage)) is None
