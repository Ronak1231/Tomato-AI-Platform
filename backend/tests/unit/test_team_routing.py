"""Edge cases of per-team routing. Providers are mocked: no network, no real keys."""

import sys

import httpx2
import pytest
from test_chaos import TOOLS, answer, assert_answered, assert_error, hosts, send
from test_chat_routing import CATALOG, GROQ_ONLY
from test_m1 import completion, gateway

from gateway import cli


def openai_down(request: httpx2.Request) -> httpx2.Response:
    if request.url.host == "openai.invalid":
        return httpx2.Response(503)
    return httpx2.Response(200, json=completion({"role": "assistant", "content": "hi"}))


@pytest.mark.parametrize("stream", [False, True])
def test_teams_do_not_affect_each_other(stream: bool) -> None:
    with gateway(answer, route_catalog=CATALOG) as (client, store, seen):
        fast = store.add(routing_policy="fastest")
        cheap = store.add(routing_policy="cheapest")
        plain = store.add()
        for key in (fast, cheap, plain, fast):
            assert_answered(send(client, key, model="auto", stream=stream), stream)
    assert hosts(seen) == ["openai", "groq", "openai", "openai"]


def test_a_team_default_wins_over_a_team_policy() -> None:
    # The database forbids this pair. The request path must still be deterministic.
    with gateway(answer, route_catalog=CATALOG) as (client, store, seen):
        key = store.add(default_provider="openai", routing_policy="cheapest")
        assert_answered(send(client, key, model="auto"), False)
    assert hosts(seen) == ["openai"]


@pytest.mark.parametrize("stream", [False, True])
def test_a_team_policy_falls_back_to_the_next_rank(stream: bool) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(503) if request.url.host == "openai.invalid" else answer(request)

    with gateway(reply, route_catalog=CATALOG) as (client, store, seen):
        response = send(client, store.add(routing_policy="fastest"), model="auto", stream=stream)
    assert_answered(response, stream)
    assert hosts(seen) == ["openai", "openai", "groq"]


@pytest.mark.parametrize("stream", [False, True])
def test_a_team_policy_honours_the_chaos_header(stream: bool) -> None:
    with gateway(answer, route_catalog=CATALOG) as (client, store, seen):
        key = store.add(routing_policy="fastest")
        response = send(client, key, "fail-provider=openai", model="auto", stream=stream)
    assert_answered(response, stream)
    assert hosts(seen) == ["groq"]


def test_an_incomplete_catalog_ignores_the_team_policy() -> None:
    with gateway(openai_down, route_catalog=GROQ_ONLY) as (client, store, seen):
        response = send(client, store.add(routing_policy="best"), model="auto")
    # No ranking and no fallback mapping: only the default provider is tried.
    assert_error(response, 502, "provider_error")
    assert hosts(seen) == ["openai"] * 2


def test_an_incomplete_catalog_then_uses_the_global_default() -> None:
    settings = {"route_catalog": GROQ_ONLY, "default_provider": "groq"}
    with gateway(answer, **settings) as (client, store, seen):
        assert_answered(send(client, store.add(routing_policy="best"), model="auto"), False)
    assert hosts(seen) == ["groq"]


def test_a_tool_request_needs_tool_support_in_every_entry() -> None:
    catalog = {"openai": CATALOG["openai"], "groq": {"m-groq": CATALOG["groq"]["m-groq"].copy()}}
    catalog["groq"]["m-groq"]["tools"] = False
    with gateway(answer, route_catalog=catalog) as (client, store, seen):
        key = store.add(routing_policy="best")
        assert_answered(send(client, key, model="auto", tools=TOOLS), False)
    assert hosts(seen) == ["openai"]


@pytest.mark.parametrize(
    "option", [["--default-provider", "openai"], ["--default-model", "m"], ["--default-model", ""]]
)
def test_the_cli_refuses_a_policy_with_a_default(
    option: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["cli", "create-team", "--name", "t", "--routing-policy", "best", *option]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
    assert "cannot be combined" in capsys.readouterr().err
