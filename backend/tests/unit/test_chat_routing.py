"""Policy routing in the request path. Providers are mocked: no network, no real keys.

All catalog values are synthetic.
"""

import json
from typing import Any

import httpx2
import pytest
from test_chaos import TOOLS, answer, assert_answered, hosts, send
from test_m1 import MAPPING, chunk, completion, gateway

from gateway.resilience import CircuitState

# "cheapest" and "best" put groq first, "fastest" puts openai first. The legacy default
# is openai, so a request that reaches groq first was routed.
CATALOG = {
    "openai": {
        "m-openai": {
            "tools": True,
            "input_inr_per_mtok": 5,
            "output_inr_per_mtok": 5,
            "speed_rank": 1,
            "quality_rank": 2,
        }
    },
    "groq": {
        "m-groq": {
            "tools": True,
            "input_inr_per_mtok": 1,
            "output_inr_per_mtok": 1,
            "speed_rank": 2,
            "quality_rank": 1,
        }
    },
}
ROUTED: dict[str, Any] = {"routing_policy": "best", "route_catalog": CATALOG}
GROQ_ONLY = {"groq": CATALOG["groq"]}


def events(output: str, name: str) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    return [line for line in lines if line["event"] == name]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "policy,expected", [("cheapest", "groq"), ("fastest", "openai"), ("best", "groq")]
)
def test_each_policy_selects_the_provider(policy: str, expected: str, stream: bool) -> None:
    with gateway(answer, routing_policy=policy, route_catalog=CATALOG) as (client, store, seen):
        response = send(client, store.add(), model="auto", stream=stream)
    assert_answered(response, stream)
    assert hosts(seen) == [expected]
    assert json.loads(seen[0].content)["model"] == f"m-{expected}"


def test_an_unknown_model_is_routed() -> None:
    with gateway(answer, **ROUTED) as (client, store, seen):
        response = send(client, store.add(), model="no-such-model")
    assert_answered(response, False)
    assert hosts(seen) == ["groq"]


def test_no_policy_keeps_the_existing_path() -> None:
    with gateway(answer, route_catalog=CATALOG) as (client, store, seen):
        response = send(client, store.add(), model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["openai"]


def test_an_explicit_model_is_not_rerouted() -> None:
    with gateway(answer, **ROUTED) as (client, store, seen):
        response = send(client, store.add(), model="m-openai")
    assert_answered(response, False)
    assert hosts(seen) == ["openai"]


@pytest.mark.parametrize(
    "defaults",
    [
        {"default_provider": "openai"},
        {"default_model": "m-openai"},
        {"default_provider": "openai", "default_model": "m-openai"},
    ],
)
def test_a_team_default_wins_over_the_policy(defaults: dict[str, str]) -> None:
    with gateway(answer, **ROUTED) as (client, store, seen):
        response = send(client, store.add(**defaults), model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["openai"]


# Each policy would choose the other provider, so the default is what decided.
@pytest.mark.parametrize("model", ["auto", "no-such-model"])
@pytest.mark.parametrize(
    "defaults,policy,expected",
    [
        ({"default_provider": "openai"}, "best", "openai"),
        ({"default_provider": "groq"}, "fastest", "groq"),
        ({"default_model": "m-openai"}, "best", "openai"),
        ({"default_provider": "groq", "default_model": "m-groq"}, "fastest", "groq"),
    ],
)
def test_a_global_default_wins_over_the_policy(
    defaults: dict[str, str], policy: str, expected: str, model: str
) -> None:
    settings = {"routing_policy": policy, "route_catalog": CATALOG, **defaults}
    with gateway(answer, **settings) as (client, store, seen):
        response = send(client, store.add(), model=model)
    assert_answered(response, False)
    assert hosts(seen) == [expected]
    assert json.loads(seen[0].content)["model"] == f"m-{expected}"


def test_a_team_policy_wins_over_the_global_policy() -> None:
    # The global "best" would choose groq.
    with gateway(answer, **ROUTED) as (client, store, seen):
        response = send(client, store.add(routing_policy="fastest"), model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["openai"]


def test_a_team_policy_wins_over_a_global_default() -> None:
    with gateway(answer, default_provider="openai", **ROUTED) as (client, store, seen):
        response = send(client, store.add(routing_policy="best"), model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["groq"]


def test_a_team_policy_needs_no_global_policy() -> None:
    with gateway(answer, route_catalog=CATALOG) as (client, store, seen):
        response = send(client, store.add(routing_policy="cheapest"), model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["groq"]


def test_a_team_policy_does_not_reroute_a_listed_model() -> None:
    with gateway(answer, route_catalog=CATALOG) as (client, store, seen):
        response = send(client, store.add(routing_policy="cheapest"), model="m-openai")
    assert_answered(response, False)
    assert hosts(seen) == ["openai"]


def test_an_unlisted_global_model_is_still_an_error() -> None:
    # Without a default provider the model belongs to the first one, as before routing.
    with gateway(answer, default_model="m-groq", **ROUTED) as (client, store, seen):
        response = send(client, store.add(), model="auto")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "model_unavailable"
    assert not seen


def test_a_team_default_wins_over_the_global_default() -> None:
    with gateway(answer, default_provider="groq", **ROUTED) as (client, store, seen):
        response = send(client, store.add(default_provider="openai"), model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["openai"]


@pytest.mark.parametrize("stream", [False, True])
def test_each_provider_is_tried_in_rank_order_within_the_limits(stream: bool) -> None:
    # MAPPING proves that legacy fallbacks are not added to the ranked list.
    with gateway(lambda _: httpx2.Response(503), fallback_models=MAPPING, **ROUTED) as (
        client,
        store,
        seen,
    ):
        response = send(client, store.add(), model="auto", stream=stream)
    assert response.status_code == 502
    assert hosts(seen) == ["groq"] * 2 + ["openai"] * 2


def test_a_failed_routed_provider_falls_back() -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "groq.invalid":
            return httpx2.Response(503)
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "hi"}))

    with gateway(reply, **ROUTED) as (client, store, seen):
        response = send(client, store.add(), model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["groq", "groq", "openai"]
    assert json.loads(seen[-1].content)["model"] == "m-openai"


def test_an_incomplete_catalog_keeps_the_existing_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "openai.invalid":
            return httpx2.Response(503)
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "hi"}))

    settings = {"routing_policy": "best", "route_catalog": GROQ_ONLY, "fallback_models": MAPPING}
    with gateway(reply, **settings) as (client, store, seen):
        response = send(client, store.add(), model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["openai", "openai", "groq"]
    warnings = events(capsys.readouterr().out, "routing_catalog_incomplete")
    assert [w["missing_providers"] for w in warnings] == [["openai"]]


def test_an_incomplete_catalog_keeps_the_existing_path_when_streaming(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "openai.invalid":
            return httpx2.Response(503)
        return answer(request)

    settings = {"routing_policy": "best", "route_catalog": GROQ_ONLY, "fallback_models": MAPPING}
    with gateway(reply, **settings) as (client, store, seen):
        response = send(client, store.add(), model="auto", stream=True)
    assert_answered(response, True)
    assert hosts(seen) == ["openai", "openai", "groq"]
    assert json.loads(seen[-1].content)["model"] == "m-groq"
    warnings = events(capsys.readouterr().out, "routing_catalog_incomplete")
    assert [w["missing_providers"] for w in warnings] == [["openai"]]


@pytest.mark.parametrize("declared", [False, True])
def test_tool_requests_need_every_provider_to_declare_tools(declared: bool) -> None:
    catalog = {
        "openai": CATALOG["openai"],
        "groq": {"m-groq": CATALOG["groq"]["m-groq"] | {"tools": declared}},
    }
    with gateway(answer, routing_policy="best", route_catalog=catalog) as (client, store, seen):
        response = send(client, store.add(), model="auto", tools=TOOLS)
    assert_answered(response, False)
    assert hosts(seen) == (["groq"] if declared else ["openai"])


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failed,other", [("groq", "openai"), ("openai", "groq")])
def test_chaos_leaves_the_other_routed_provider(failed: str, other: str, stream: bool) -> None:
    with gateway(answer, **ROUTED) as (client, store, seen):
        chaos = f"fail-provider={failed}"
        response = send(client, store.add(), chaos, model="auto", stream=stream)
        breakers = set(client.app.state.executor.breakers._breakers)
    assert_answered(response, stream)
    assert hosts(seen) == [other]
    assert breakers == {other}


def test_an_open_breaker_is_skipped() -> None:
    with gateway(answer, **ROUTED) as (client, store, seen):
        client.app.state.executor.breakers.get("groq")._move_to(CircuitState.OPEN)
        response = send(client, store.add(), model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["openai"]


def test_no_fallback_after_the_first_chunk() -> None:
    def reply(_: httpx2.Request) -> httpx2.Response:
        text = f"data: {json.dumps(chunk({'content': 'a'}))}\n\ndata: {{broken\n\n"
        return httpx2.Response(200, text=text, headers={"content-type": "text/event-stream"})

    with gateway(reply, **ROUTED) as (client, store, seen):
        response = send(client, store.add(), model="auto", stream=True)
    assert '"code":"provider_error"' in response.text and "[DONE]" not in response.text
    assert hosts(seen) == ["groq"]


def test_the_routing_log_holds_only_configured_names(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with gateway(answer, **ROUTED) as (client, store, _):
        key = store.add()
        send(client, key, model="secret-model-name")
    output = capsys.readouterr().out
    applied = events(output, "routing_policy_applied")
    assert [a["candidates"] for a in applied] == [["groq/m-groq", "openai/m-openai"]]
    assert "secret-model-name" not in output and key not in output
