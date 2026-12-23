"""The X-Tomato-Chaos header. Providers are mocked at the HTTP layer: no network, no real keys."""

import json
from typing import Any

import httpx2
import pytest
from test_m1 import MAPPING, chunk, completion, gateway, stream_of

from gateway.providers import ProviderRegistry
from gateway.resilience import CircuitState, Failure, FailureKind

HEADER = "X-Tomato-Chaos"
BOTH_WAYS = {
    "m-openai": {"groq": {"model": "m-groq"}},
    "m-groq": {"openai": {"model": "m-openai"}},
}
TOOLS = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}]


def answer(request: httpx2.Request) -> httpx2.Response:
    if json.loads(request.content)["stream"]:
        return stream_of(chunk({"content": "hi"}))
    return httpx2.Response(200, json=completion({"role": "assistant", "content": "hi"}))


def send(client: Any, key: str | None, chaos: str | None = None, **body: Any) -> Any:
    payload = {"model": "m-openai", "messages": [{"role": "user", "content": "x"}]} | body
    headers = {} if key is None else {"Authorization": f"Bearer {key}"}
    if chaos is not None:
        headers[HEADER] = chaos
    return client.post("/v1/chat/completions", json=payload, headers=headers)


def hosts(seen: list[httpx2.Request]) -> list[str]:
    return [request.url.host.removesuffix(".invalid") for request in seen]


def assert_answered(response: Any, stream: bool) -> None:
    assert response.status_code == 200, response.text
    if stream:
        assert '"content":"hi"' in response.text and response.text.endswith("data: [DONE]\n\n")
    else:
        assert response.json()["choices"][0]["message"]["content"] == "hi"


def assert_error(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json()["error"]["code"] == code


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failed,other", [("openai", "groq"), ("groq", "openai")])
def test_the_failed_primary_is_replaced(failed: str, other: str, stream: bool) -> None:
    with gateway(answer, fallback_models=BOTH_WAYS) as (client, store, seen):
        chaos = f"fail-provider={failed}"
        response = send(client, store.add(), chaos, model=f"m-{failed}", stream=stream)
    assert_answered(response, stream)
    assert hosts(seen) == [other]
    assert json.loads(seen[0].content)["model"] == f"m-{other}"
    assert HEADER not in seen[0].headers


@pytest.mark.parametrize("stream", [False, True])
def test_failing_another_provider_leaves_the_primary(stream: bool) -> None:
    with gateway(answer, fallback_models=MAPPING) as (client, store, seen):
        response = send(client, store.add(), "fail-provider=groq", stream=stream)
    assert_answered(response, stream)
    assert hosts(seen) == ["openai"]


@pytest.mark.parametrize("stream", [False, True])
def test_the_excluded_provider_is_not_a_fallback(stream: bool) -> None:
    with gateway(lambda _: httpx2.Response(503), fallback_models=MAPPING) as (client, store, seen):
        response = send(client, store.add(), "fail-provider=groq", stream=stream)
    assert_error(response, 502, "provider_error")
    assert hosts(seen) == ["openai"] * 2


@pytest.mark.parametrize("stream", [False, True])
def test_no_compatible_provider_left(stream: bool) -> None:
    with gateway(answer) as (client, store, seen):
        response = send(client, store.add(), "fail-provider=openai", stream=stream)
    assert_error(response, 503, "provider_unavailable")
    assert not seen


def test_failing_the_only_provider() -> None:
    with gateway(answer) as (client, store, seen):
        only = client.app.state.providers.get("openai")
        client.app.state.providers = ProviderRegistry()
        client.app.state.providers.register(only)
        response = send(client, store.add(), "fail-provider=openai")
    assert_error(response, 503, "provider_unavailable")
    assert not seen


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("declared", [False, True])
def test_tool_restrictions_still_apply(declared: bool, stream: bool) -> None:
    mapping = {"m-openai": {"groq": {"model": "m-groq", "tools": declared}}}
    with gateway(answer, fallback_models=mapping) as (client, store, seen):
        chaos = "fail-provider=openai"
        response = send(client, store.add(), chaos, tools=TOOLS, stream=stream)
    if declared:
        assert_answered(response, stream)
        assert hosts(seen) == ["groq"] and json.loads(seen[0].content)["tools"] == TOOLS
    else:
        assert_error(response, 503, "provider_unavailable")
        assert not seen


def test_auto_with_a_team_default() -> None:
    with gateway(answer, fallback_models=BOTH_WAYS) as (client, store, seen):
        key = store.add(default_provider="groq", default_model="m-groq")
        response = send(client, key, "fail-provider=groq", model="auto")
    assert_answered(response, False)
    assert hosts(seen) == ["openai"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "value",
    [
        "",
        "openai",
        "fail-provider=",
        "fail-provider=secret-value",
        "fail-provider=OpenAI",
        "fail-provider = openai",
        "FAIL-PROVIDER=openai",
        "fail-provider=openai,groq",
        "fail-provider=openai; fail-provider=groq",
    ],
)
def test_invalid_values_and_unknown_providers(value: str, stream: bool) -> None:
    with gateway(answer, fallback_models=MAPPING) as (client, store, seen):
        response = send(client, store.add(), value, stream=stream)
    assert_error(response, 400, "invalid_chaos_header")
    assert "secret-value" not in response.text and not seen


def test_a_repeated_header_is_invalid() -> None:
    with gateway(answer, fallback_models=MAPPING) as (client, store, seen):
        headers = [
            ("Authorization", f"Bearer {store.add()}"),
            (HEADER, "fail-provider=openai"),
            (HEADER, "fail-provider=groq"),
        ]
        body = {"model": "m-openai", "messages": [{"role": "user", "content": "x"}]}
        response = client.post("/v1/chat/completions", json=body, headers=headers)
    assert_error(response, 400, "invalid_chaos_header")
    assert not seen


@pytest.mark.parametrize("value", ["fail-provider=openai", "nonsense"])
def test_authentication_comes_first(value: str) -> None:
    with gateway(answer) as (client, _, seen):
        response = send(client, None, value)
    assert_error(response, 401, "invalid_api_key")
    assert not seen


@pytest.mark.parametrize("stream", [False, True])
def test_the_next_request_uses_the_provider_again(stream: bool) -> None:
    with gateway(answer, fallback_models=MAPPING) as (client, store, seen):
        key = store.add()
        first = send(client, key, "fail-provider=openai", stream=stream)
        second = send(client, key, stream=stream)
    assert_answered(first, stream)
    assert_answered(second, stream)
    assert hosts(seen) == ["groq", "openai"]


@pytest.mark.parametrize("stream", [False, True])
def test_no_breaker_is_created_for_the_excluded_provider(stream: bool) -> None:
    with gateway(answer, fallback_models=MAPPING) as (client, store, _):
        assert_answered(send(client, store.add(), "fail-provider=openai", stream=stream), stream)
        assert set(client.app.state.executor.breakers._breakers) == {"groq"}


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("state", ["failing", "cooling", "open", "half_open"])
def test_breaker_state_is_unchanged(state: str, stream: bool) -> None:
    with gateway(answer, fallback_models=MAPPING) as (client, store, seen):
        circuit = client.app.state.executor.breakers.get("openai")
        if state in ("failing", "cooling"):
            kind = FailureKind.SERVER_ERROR if state == "failing" else FailureKind.RATE_LIMITED
            permit = circuit.acquire()
            assert permit is not None
            permit.failed(Failure(kind, retry_after=60))
        else:
            circuit._move_to(CircuitState.OPEN if state == "open" else CircuitState.HALF_OPEN)
        before = dict(vars(circuit))
        response = send(client, store.add(), "fail-provider=openai", stream=stream)
        assert vars(circuit) == before
    assert_answered(response, stream)
    assert hosts(seen) == ["groq"]


def test_only_the_validated_name_is_logged(capsys: pytest.CaptureFixture[str]) -> None:
    with gateway(answer, fallback_models=MAPPING) as (client, store, _):
        key = store.add()
        send(client, key, "fail-provider=openai")
        send(client, key, "fail-provider=secret-value")
    output = capsys.readouterr().out
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    excluded = [e for e in events if e["event"] == "chaos_provider_excluded"]
    assert [e["provider"] for e in excluded] == ["openai"]
    assert "secret-value" not in output and "fail-provider" not in output


def test_provider_names_match_the_eval_endpoint() -> None:
    with gateway(answer, fallback_models=BOTH_WAYS, eval_hooks_enabled=True) as (client, store, _):
        key = store.add()
        names = client.get("/api/eval/providers").json()["providers"]
        for name in names:
            response = send(client, key, f"fail-provider={name}", model=f"m-{name}")
            assert_answered(response, False)
    assert names == ["openai", "groq"]
