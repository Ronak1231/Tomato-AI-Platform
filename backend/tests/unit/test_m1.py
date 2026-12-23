"""M1 gateway behaviour. Providers are mocked at the HTTP layer: no network, no real keys."""

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from openai import AsyncOpenAI
from pydantic import ValidationError

from gateway.auth import generate_key, hash_key
from gateway.chat import ProviderStreamResponse
from gateway.config import Settings
from gateway.db import KeyRecord, NewTeam
from gateway.main import create_app
from gateway.providers import (
    GroqProvider,
    Provider,
    ProviderRegistry,
    build_registry,
    uses_tools,
)

PEPPER = "unit-test-pepper-" + "x" * 32
ARGUMENTS = '{"order_id": "A1",  "amount": 10.50}'
TOOL_CALL = {"id": "call_1", "type": "function", "function": {"name": "f", "arguments": ARGUMENTS}}
Handler = Callable[[httpx2.Request], httpx2.Response]
MAPPING = {"m-openai": {"groq": {"model": "m-groq", "tools": False}}}


@dataclass
class MemoryStore:
    keys: dict[str, KeyRecord] = field(default_factory=dict)
    teams: list[NewTeam] = field(default_factory=list)
    touched: int = 0

    def add(self, **changes: Any) -> str:
        key, prefix = generate_key()
        record = KeyRecord(uuid.uuid4(), hash_key(key, PEPPER), True, uuid.uuid4(), True)
        self.keys[prefix] = replace(record, **changes)
        return key

    async def find_key(self, prefix: str) -> KeyRecord | None:
        return self.keys.get(prefix)

    async def touch_key(self, key_id: uuid.UUID) -> None:
        self.touched += 1

    async def create_team(self, team: NewTeam) -> None:
        self.teams.append(team)
        record = KeyRecord(uuid.uuid4(), team.key_hash, True, uuid.uuid4(), True)
        self.keys[team.key_prefix] = record


def make_settings(**values: Any) -> Settings:
    base: dict[str, Any] = {
        "postgres_password": "unit-test-only",
        "redis_password": "unit-test-only",
        "api_key_pepper": PEPPER,
    }
    return Settings(_env_file=None, **(base | values))


def completion(message: dict[str, Any], finish: str = "stop") -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "m-openai",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }


def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m-openai",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def stream_of(*chunks: dict[str, Any]) -> httpx2.Response:
    text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx2.Response(200, text=text, headers={"content-type": "text/event-stream"})


def mocked(cls: type[Provider], name: str, handler: Handler) -> Provider:
    client = AsyncOpenAI(
        api_key="provider-secret",
        base_url=f"https://{name}.invalid/v1",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return cls(name, client, [f"m-{name}"])


@contextmanager
def gateway(
    handler: Handler | None = None, **settings: Any
) -> Iterator[tuple[TestClient, MemoryStore, list[httpx2.Request]]]:
    seen: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if handler:
            return handler(request)
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "hi"}))

    app = create_app(make_settings(**settings))
    with TestClient(app) as client:
        store = MemoryStore()
        registry = ProviderRegistry()
        registry.register(mocked(Provider, "openai", record))
        registry.register(mocked(GroqProvider, "groq", record))
        app.state.store = store
        app.state.providers = registry
        yield client, store, seen


def chat(client: TestClient, key: str, **body: Any) -> Any:
    payload = {"model": "m-openai", "messages": [{"role": "user", "content": "hello"}]} | body
    headers = {"Authorization": f"Bearer {key}", "X-Request-ID": "req-1"}
    return client.post("/v1/chat/completions", json=payload, headers=headers)


def test_keys_are_random_and_only_an_hmac_is_derived() -> None:
    first, second = generate_key(), generate_key()
    assert first[0] != second[0] and first[0].startswith(f"tap_{first[1]}_")
    digest = hash_key(first[0], PEPPER)
    assert len(digest) == 64 and first[0] not in digest
    assert digest != hash_key(first[0], PEPPER + "y")


def test_completion_and_request_id_propagation() -> None:
    with gateway() as (client, store, seen):
        response = chat(client, store.add(), max_tokens=7, temperature=0.2)
    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "hi"
    assert response.json()["usage"]["total_tokens"] == 5
    assert seen[0].headers["X-Request-ID"] == response.headers["X-Request-ID"] == "req-1"
    sent = json.loads(seen[0].content)
    assert sent["max_completion_tokens"] == 7 and "max_tokens" not in sent
    assert store.touched == 1


@pytest.mark.parametrize("header", [None, "Basic abc", "Bearer nonsense"])
def test_missing_or_malformed_key(header: str | None) -> None:
    with gateway() as (client, _, seen):
        response = client.post(
            "/v1/chat/completions", json={}, headers={"Authorization": header} if header else {}
        )
    assert response.status_code == 401 and not seen
    assert response.json()["error"]["type"] == "authentication_error"


def test_wrong_secret_with_a_known_prefix() -> None:
    with gateway() as (client, store, _):
        key = store.add()
        forged = key[:-1] + ("A" if key[-1] != "A" else "B")
        assert chat(client, forged).status_code == 401
        assert chat(client, generate_key()[0]).status_code == 401


@pytest.mark.parametrize(
    "change,code",
    [({"key_active": False}, "api_key_revoked"), ({"team_active": False}, "team_inactive")],
)
def test_revoked_key_and_inactive_team(change: dict[str, bool], code: str) -> None:
    with gateway() as (client, store, seen):
        response = chat(client, store.add(**change))
    assert response.status_code == 403 and response.json()["error"]["code"] == code
    assert not seen


def test_auth_without_pepper_is_unavailable() -> None:
    with gateway(api_key_pepper=None) as (client, store, _):
        assert chat(client, store.add()).status_code == 503


@pytest.mark.parametrize("model", ["auto", "no-such-model"])
def test_auto_and_unknown_models_use_the_team_default(model: str) -> None:
    with gateway() as (client, store, seen):
        key = store.add(default_provider="groq", default_model="m-groq")
        assert chat(client, key, model=model).status_code == 200
    assert seen[0].url.host == "groq.invalid"
    assert json.loads(seen[0].content)["model"] == "m-groq"


def test_known_model_picks_its_provider_and_auto_uses_settings_default() -> None:
    with gateway(default_provider="groq") as (client, store, seen):
        key = store.add()
        chat(client, key, model="m-openai")
        chat(client, key, model="auto")
    assert [r.url.host for r in seen] == ["openai.invalid", "groq.invalid"]


def test_unconfigured_default_is_not_silently_replaced() -> None:
    with gateway() as (client, store, seen):
        key = store.add(default_provider="elsewhere")
        assert chat(client, key, model="auto").status_code == 503
    assert not seen


def test_groq_adapter_maps_developer_role() -> None:
    with gateway() as (client, store, seen):
        messages = [{"role": "developer", "content": "a"}, {"role": "user", "content": "b"}]
        chat(client, store.add(), model="m-groq", messages=messages)
    assert json.loads(seen[0].content)["messages"][0]["role"] == "system"


def test_tool_calls_round_trip_exactly() -> None:
    answer = {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]}
    tools = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}]

    def reply(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=completion(answer, "tool_calls"))

    with gateway(reply) as (client, store, seen):
        key = store.add()
        first = chat(client, key, tools=tools, tool_choice="auto")
        history = [
            {"role": "user", "content": "x"},
            first.json()["choices"][0]["message"] | {"refusal": None},
            {"role": "tool", "tool_call_id": "call_1", "content": "done"},
        ]
        second = chat(client, key, messages=history, tools=tools)
    assert first.json()["choices"][0]["message"]["tool_calls"] == [TOOL_CALL]
    assert first.json()["choices"][0]["finish_reason"] == "tool_calls"
    assert second.status_code == 200
    forwarded = json.loads(seen[1].content)["messages"]
    assert forwarded[1]["tool_calls"] == [TOOL_CALL]
    assert forwarded[2]["tool_call_id"] == "call_1"


@pytest.mark.parametrize("model", ["m-openai", "m-groq"])
@pytest.mark.parametrize("content", [None, "No."])
def test_assistant_refusal_is_forwarded_unchanged(model: str, content: str | None) -> None:
    message = {"role": "assistant", "content": content, "refusal": "I cannot help with that."}
    messages = [{"role": "user", "content": "x"}, message, {"role": "user", "content": "y"}]
    with gateway() as (client, store, seen):
        response = chat(client, store.add(), model=model, messages=messages)
    assert response.status_code == 200, response.text
    expected = {key: value for key, value in message.items() if value is not None}
    assert json.loads(seen[0].content)["messages"][1] == expected


def test_refusal_is_dropped_from_other_roles() -> None:
    messages = [{"role": "user", "content": "x", "refusal": "ignored"}]
    with gateway() as (client, store, seen):
        response = chat(client, store.add(), messages=messages)
    assert response.status_code == 200, response.text
    assert json.loads(seen[0].content)["messages"] == [{"role": "user", "content": "x"}]


def test_streaming_frames_and_tool_call_deltas() -> None:
    deltas = [
        {"role": "assistant", "content": "He"},
        {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "f", "arguments": '{"a":'},
                }
            ]
        },
        {"tool_calls": [{"index": 0, "function": {"arguments": " 1}"}}]},
    ]
    chunks = [chunk(d) for d in deltas] + [chunk({}, "tool_calls") | {"x_groq": {"id": "z"}}]
    with gateway(lambda _: stream_of(*chunks)) as (client, store, _):
        response = chat(client, store.add(), stream=True)
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [e for e in response.text.split("\n\n") if e]
    assert all(e.startswith("data: ") for e in events) and events[-1] == "data: [DONE]"
    received = [json.loads(e[6:]) for e in events[:-1]]
    assert [c["choices"][0]["delta"] for c in received] == [*deltas, {}]
    assert "x_groq" not in response.text


@pytest.mark.parametrize("model", ["m-openai", "m-groq"])
def test_streaming_include_usage(model: str) -> None:
    usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    tool_delta = {"tool_calls": [{"index": 0} | TOOL_CALL]}
    chunks = [
        chunk(tool_delta) | {"usage": None},
        chunk({}, "tool_calls") | {"usage": None},
        chunk({}) | {"choices": [], "usage": usage},
    ]
    with gateway(lambda _: stream_of(*chunks)) as (client, store, seen):
        response = chat(
            client, store.add(), model=model, stream=True, stream_options={"include_usage": True}
        )
    assert response.status_code == 200, response.text
    assert json.loads(seen[0].content)["stream_options"] == {"include_usage": True}
    events = [e for e in response.text.split("\n\n") if e]
    assert events[-1] == "data: [DONE]" and events.count("data: [DONE]") == 1
    received = [json.loads(e[6:]) for e in events[:-1]]
    assert received == chunks


def test_failure_mid_stream_sends_an_error_and_no_done() -> None:
    def reply(_: httpx2.Request) -> httpx2.Response:
        text = f"data: {json.dumps(chunk({'content': 'a'}))}\n\ndata: {{broken\n\n"
        return httpx2.Response(200, text=text, headers={"content-type": "text/event-stream"})

    with gateway(reply) as (client, store, _):
        response = chat(client, store.add(), stream=True)
    assert '"code":"provider_error"' in response.text and "[DONE]" not in response.text


@pytest.mark.parametrize(
    "upstream,status", [(400, 400), (401, 502), (404, 502), (429, 503), (500, 502)]
)
@pytest.mark.parametrize("stream", [False, True])
def test_provider_errors_are_normalised(upstream: int, status: int, stream: bool) -> None:
    def reply(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(upstream, json={"error": {"message": "leak provider-secret"}})

    with gateway(reply, fallback_models=MAPPING) as (client, store, seen):
        response = chat(client, store.add(), stream=stream)
    assert response.status_code == status and "leak" not in response.text
    # 429 falls back, and 500 also retries first, streaming or not.
    assert len(seen) == {429: 2, 500: 4}.get(upstream, 1)


def test_fallback_succeeds_when_the_primary_fails() -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "openai.invalid":
            return httpx2.Response(503)
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "ok"}))

    with gateway(reply, fallback_models=MAPPING) as (client, store, seen):
        response = chat(client, store.add())
    assert response.status_code == 200, response.text
    assert [r.url.host for r in seen] == ["openai.invalid"] * 2 + ["groq.invalid"]
    assert json.loads(seen[-1].content)["model"] == "m-groq"
    assert seen[-1].headers["X-Request-ID"] == "req-1"


@pytest.mark.parametrize(
    "bad",
    [
        httpx2.Response(200, text="<html>oops</html>", headers={"content-type": "text/html"}),
        httpx2.Response(200, text="{broken", headers={"content-type": "application/json"}),
        httpx2.Response(200, json={"unexpected": True}),
    ],
)
def test_unusable_success_response_falls_back(bad: httpx2.Response) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "openai.invalid":
            return bad
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "ok"}))

    with gateway(reply, fallback_models=MAPPING) as (client, store, seen):
        response = chat(client, store.add())
    assert response.status_code == 200, response.text
    assert [r.url.host for r in seen] == ["openai.invalid", "groq.invalid"]


def test_no_mapping_means_no_model_substitution() -> None:
    with gateway(lambda _: httpx2.Response(503), default_model="m-groq") as (client, store, seen):
        response = chat(client, store.add(default_model="m-groq"))
    assert response.status_code == 502
    assert [r.url.host for r in seen] == ["openai.invalid"] * 2


@pytest.mark.parametrize("declared", [False, True])
def test_tool_request_falls_back_only_to_a_declared_model(declared: bool) -> None:
    tools = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}]
    mapping = {"m-openai": {"groq": {"model": "m-groq", "tools": declared}}}

    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "openai.invalid":
            return httpx2.Response(503)
        return httpx2.Response(200, json=completion({"role": "assistant", "content": "ok"}))

    with gateway(reply, fallback_models=mapping) as (client, store, seen):
        response = chat(client, store.add(), tools=tools)
    assert response.status_code == (200 if declared else 502)
    assert len(seen) == (3 if declared else 2)
    if declared:
        assert json.loads(seen[-1].content)["tools"] == tools


def registry_of(**models: list[str]) -> ProviderRegistry:
    registry = ProviderRegistry()
    for name, listed in models.items():
        registry.register(Provider(name, None, listed))  # type: ignore[arg-type]
    return registry


@pytest.mark.parametrize(
    "listed,target,needs_tools,expected",
    [
        (["a"], None, False, "a"),  # same model
        (["a"], None, True, None),  # same name is not a tool declaration
        (["a"], ("a", False), True, None),
        (["a"], ("a", True), True, "a"),
        (["b", "a"], ("b", False), False, "a"),  # same model before the mapping
        (["b", "a"], ("b", True), True, "b"),  # only the mapped one is declared
        (["b"], ("b", False), False, "b"),  # mapped
        (["b"], ("b", False), True, None),
        (["b"], ("b", True), True, "b"),
        (["b"], None, False, None),  # no mapping
        (["b"], ("c", True), False, None),  # target not listed
    ],
)
def test_fallback_model_selection(
    listed: list[str],
    target: tuple[str, bool] | None,
    needs_tools: bool,
    expected: str | None,
) -> None:
    registry = registry_of(openai=["a"], groq=listed)
    primary = registry.get("openai")
    assert primary is not None
    mapping = {"a": {"groq": {"model": target[0], "tools": target[1]}}} if target else {}
    settings = make_settings(fallback_models=mapping)
    chosen = registry.fallbacks(primary, "a", needs_tools, settings)
    assert [model for _, model in chosen] == ([expected] if expected else [])


def test_incompatible_provider_is_skipped_for_the_next_one() -> None:
    registry = registry_of(openai=["a"], other=["x"], groq=["b"])
    primary = registry.get("openai")
    assert primary is not None
    settings = make_settings(fallback_models={"a": {"groq": {"model": "b"}}})
    chosen = registry.fallbacks(primary, "a", False, settings)
    assert [(p.name, model) for p, model in chosen] == [("groq", "b")]


@pytest.mark.parametrize(
    "extra,message,expected",
    [
        ({}, {"role": "user", "content": "x"}, False),
        ({"tools": []}, {"role": "user", "content": "x"}, True),
        ({"tool_choice": "none"}, {"role": "user", "content": "x"}, True),
        ({"parallel_tool_calls": False}, {"role": "user", "content": "x"}, True),
        ({}, {"role": "assistant", "tool_calls": [TOOL_CALL]}, True),
        ({}, {"role": "tool", "tool_call_id": "call_1", "content": "x"}, True),
    ],
)
def test_tool_request_detection(
    extra: dict[str, Any], message: dict[str, Any], expected: bool
) -> None:
    assert uses_tools({"messages": [message], **extra}) is expected


def test_fallback_models_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    assert make_settings().fallback_models == {}
    monkeypatch.setenv("TAP_FALLBACK_MODELS", '{"a":{"groq":{"model":"b"}}}')
    target = make_settings().fallback_models["a"]["groq"]
    assert (target.model, target.tools) == ("b", False)
    for bad in ({"a": {"grok": {"model": "b"}}}, {"a": {"groq": {"model": "b", "tools": 1}}}):
        with pytest.raises(ValidationError):
            make_settings(fallback_models=bad)


def test_provider_timeout() -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    with gateway(reply) as (client, store, _):
        response = chat(client, store.add())
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "provider_timeout"


@pytest.mark.parametrize(
    "body",
    [
        {"messages": []},
        {"n": 2},
        {"temperature": 3},
        {"max_tokens": 1, "max_completion_tokens": 1},
        {"messages": [{"role": "tool", "content": "secret prompt"}]},
        {"messages": [{"role": "assistant", "content": None, "refusal": None}]},
        {"messages": [{"role": "user", "content": None, "refusal": "secret prompt"}]},
    ],
)
def test_invalid_requests(body: dict[str, Any]) -> None:
    with gateway() as (client, store, seen):
        response = chat(client, store.add(), **body)
    assert response.status_code == 422 and not seen
    assert response.json()["error"]["code"] == "invalid_request"
    assert "secret prompt" not in response.text


def test_database_failure_is_a_safe_503() -> None:
    async def fail(prefix: str) -> KeyRecord | None:
        raise OSError("db-host.internal refused")

    with gateway() as (client, store, _):
        key = store.add()
        store.find_key = fail  # type: ignore[method-assign]
        response = chat(client, key)
    assert response.status_code == 503 and "db-host" not in response.text


def test_eval_hooks_are_off_by_default() -> None:
    with gateway() as (client, store, _):
        assert client.post("/api/eval/team").status_code == 404
        assert client.get("/api/eval/providers").status_code == 404
    assert not store.teams


def test_eval_hooks_create_a_working_key() -> None:
    with gateway(eval_hooks_enabled=True) as (client, store, _):
        assert client.get("/api/eval/providers").json() == {"providers": ["openai", "groq"]}
        empty = client.post("/api/eval/team")
        full = client.post(
            "/api/eval/team", json={"rpm": 60, "budget_inr": 100, "blocked_topics": ["x"]}
        )
        assert empty.status_code == full.status_code == 200
        assert list(full.json()) == ["api_key"]
        assert chat(client, full.json()["api_key"]).status_code == 200
    assert (store.teams[1].rpm, store.teams[1].budget_inr) == (60, 100)
    assert store.teams[1].blocked_topics == ["x"]


def test_eval_hooks_need_a_pepper() -> None:
    with pytest.raises(ValidationError):
        make_settings(eval_hooks_enabled=True, api_key_pepper=None)


def test_registry_holds_only_fully_configured_providers() -> None:
    registry = build_registry(
        make_settings(openai_api_key="k", openai_models="a, b", groq_api_key="k")
    )
    assert registry.names() == ["openai"]
    provider = registry.get("openai")
    assert provider is not None and provider.models == ["a", "b"]
    with pytest.raises(ValueError, match="already registered"):
        registry.register(provider)
    assert (
        build_registry(
            make_settings(openai_api_key="k", openai_models="a", openai_enabled=False)
        ).names()
        == []
    )
    assert "provider-key" not in repr(make_settings(groq_api_key="provider-key"))


async def test_client_disconnect_closes_the_provider_stream() -> None:
    class Upstream:
        closed = False

        async def __aiter__(self) -> Any:
            while True:
                yield None

        async def close(self) -> None:
            self.closed = True

    upstream = Upstream()
    response = ProviderStreamResponse(upstream)  # type: ignore[arg-type]

    async def receive() -> Any:
        return {"type": "http.disconnect"}

    async def send(message: Any) -> None:
        if message["type"] == "http.response.body":
            raise OSError("client went away")

    scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
    with pytest.raises(Exception):  # noqa: B017 - Starlette raises ClientDisconnect
        await response(scope, receive, send)
    assert upstream.closed
