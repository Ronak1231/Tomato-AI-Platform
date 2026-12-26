"""POST /v1/chat/completions."""

import asyncio
import json
import re
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Annotated, Any

import anyio
import structlog
from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.types import Receive, Scope, Send

from gateway.auth import authenticate
from gateway.cache import SemanticCache, build_cache_key, build_context_hash
from gateway.config import Settings
from gateway.db import KeyRecord
from gateway.disconnect import ClientDisconnected, run_until_disconnect
from gateway.errors import ApiError, error_body
from gateway.execution import PrimedStream, ResilientExecutor
from gateway.experiments import (
    AbAssignment,
    AbObservation,
    ExperimentStore,
    execute_shadow_call,
    pick_ab_assignment,
)
from gateway.guardrails import (
    GuardrailEventRecord,
    GuardrailStore,
    check_blocked_topics,
    detect_prompt_injection,
    redact_messages,
    redact_pii,
    redact_value,
    validate_json_output,
)
from gateway.providers import Provider, ProviderRegistry, normalize_error, uses_tools
from gateway.ratelimit import enforce_rate_limit
from gateway.routing import rank_candidates
from gateway.schemas import ChatRequest
from gateway.usage import (
    RequestRecord,
    RequestRecorder,
    estimate_input_tokens,
    max_candidate_cost_inr,
    price_for,
)

router = APIRouter(tags=["openai"])

CHAOS_HEADER = "X-Tomato-Chaos"
_CHAOS_VALUE = re.compile(r"fail-provider=(.+)")


def chaos_provider(values: list[str] | None, registry: ProviderRegistry) -> str | None:
    """The registered provider this request treats as failing, or None without the header."""
    if not values:
        return None
    match = _CHAOS_VALUE.fullmatch(values[0]) if len(values) == 1 else None
    if match is None or registry.get(match[1]) is None:
        # The value is not echoed or logged: it is unchecked input.
        raise ApiError(400, "invalid_chaos_header", "Invalid X-Tomato-Chaos header.")
    return match[1]


def routed_candidates(
    registry: ProviderRegistry,
    settings: Settings,
    key: KeyRecord,
    requested: str,
    needs_tools: bool,
) -> list[tuple[Provider, str]]:
    """The candidates in routing policy order, or [] to use resolve and fallbacks.

    The policy applies to "auto" and unknown model names. A team default wins over every
    policy. The team's own policy comes next, then a global default, then the global
    policy. A policy is used only if the catalog gives every registered provider an
    eligible model.
    """
    policy = key.routing_policy or settings.routing_policy
    if policy is None:
        return []
    providers = [p for name in registry.names() if (p := registry.get(name)) is not None]
    if requested != "auto" and any(requested in p.models for p in providers):
        return []
    log = structlog.get_logger("gateway.chat")
    reason = None
    if key.default_provider is not None or key.default_model is not None:
        reason = "team_default"
    elif key.routing_policy is None and (
        settings.default_provider is not None or settings.default_model is not None
    ):
        reason = "global_default"
    if reason is not None:
        # Fixed strings and configured values only.
        log.info("routing_policy_bypassed", policy=policy, reason=reason)
        return []
    ranked = rank_candidates(policy, settings.route_catalog, providers, needs_tools=needs_tools)
    covered = {provider.name for provider, _ in ranked}
    missing = [p.name for p in providers if p.name not in covered]
    if missing:
        # A partial list would drop these providers from the fallback chain.
        log.warning(
            "routing_catalog_incomplete",
            policy=policy,
            missing_providers=missing,
            needs_tools=needs_tools,
        )
        return []
    if ranked:
        # Configured names only: the requested name is unchecked input.
        order = [f"{provider.name}/{model}" for provider, model in ranked]
        log.info("routing_policy_applied", policy=policy, candidates=order)
    return ranked


def _event(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"


async def sse(upstream: PrimedStream, include_usage: bool = False) -> AsyncIterator[str]:
    """Forwards each chunk as it arrives. A failed stream ends without [DONE].

    Usage is always requested upstream. A client that did not ask for it does not see it.
    """
    try:
        async for chunk in upstream:
            payload = chunk.model_dump(mode="json", exclude_unset=True)
            payload.pop("x_groq", None)
            if not include_usage and "usage" in payload:
                usage = payload.pop("usage")
                if usage is not None and not payload.get("choices"):
                    continue  # the extra chunk that only carries usage
            yield _event(payload)
    except Exception as error:
        safe = normalize_error(error)
        structlog.get_logger("gateway.chat").warning(
            "provider_stream_failed", error_type=type(error).__name__
        )
        yield _event(error_body(safe.status, safe.code, safe.message))
        return
    yield "data: [DONE]\n\n"


class ProviderStreamResponse(StreamingResponse):
    """Closes the provider stream however the response ends, including a client disconnect."""

    def __init__(
        self,
        upstream: PrimedStream,
        include_usage: bool = False,
        headers: dict[str, str] | None = None,
    ) -> None:
        merged = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        if headers:
            merged.update(headers)
        super().__init__(
            sse(upstream, include_usage),
            media_type="text/event-stream",
            headers=merged,
        )
        self.upstream = upstream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.upstream.close()


@router.post("/v1/chat/completions")
async def chat_completions(
    body: ChatRequest,
    request: Request,
    key: Annotated[KeyRecord, Depends(authenticate)],
    chaos: Annotated[list[str] | None, Header(alias=CHAOS_HEADER)] = None,
) -> Response:
    started = time.perf_counter()
    rate_headers = await enforce_rate_limit(request, key)
    registry: ProviderRegistry = request.app.state.providers
    excluded = chaos_provider(chaos, registry)
    settings: Settings = request.app.state.settings
    params = body.provider_params()
    needs_tools = uses_tools(params)
    experiment_store: ExperimentStore | None = getattr(request.app.state, "experiment_store", None)
    headers = getattr(request, "headers", {})
    ab_assignment: AbAssignment | None = None
    if experiment_store is not None and body.model.strip().lower() == "auto":
        active_exp = await experiment_store.active_experiment_for_team(key.team_id)
        if active_exp is not None:
            sticky = body.user or headers.get("X-Tomato-Session")
            picked = pick_ab_assignment(active_exp, sticky_key=sticky)
            if registry.get(picked.provider) is not None:
                ab_assignment = picked

    ab_provider = registry.get(ab_assignment.provider) if ab_assignment is not None else None
    if ab_assignment is not None and ab_provider is not None:
        provider, model = ab_provider, ab_assignment.model
        fallbacks = registry.fallbacks(provider, model, needs_tools, settings)
        candidates = [(provider, model), *fallbacks]
        rate_headers = {**rate_headers, "X-Tomato-AB-Variant": ab_assignment.variant}
    else:
        candidates = routed_candidates(registry, settings, key, body.model, needs_tools)
        if candidates:
            provider, model = candidates[0]
        else:
            provider, model = registry.resolve(
                body.model, key.default_provider, key.default_model, settings
            )
            fallbacks = registry.fallbacks(provider, model, needs_tools, settings)
            candidates = [(provider, model), *fallbacks]
    params = {**params, "model": model}
    include_usage = False
    if body.stream:
        include_usage = body.stream_options is not None and body.stream_options.include_usage
        params["stream_options"] = {"include_usage": True}  # for the usage ledger
    request_id = str(structlog.contextvars.get_contextvars().get("request_id", ""))

    # M5 Guardrails: blocked topics, prompt injection risk check, PII redaction.
    guardrail_store: GuardrailStore | None = getattr(request.app.state, "guardrails", None)
    guardrails_on = settings.guardrails_enabled and bool(key.guardrail_config.get("enabled", True))
    guardrail_action: str | None = None
    pii_redacted = False
    if guardrails_on:
        topics = [*key.blocked_topics, *key.guardrail_config.get("blocked_topics", [])]
        matched_topic = check_blocked_topics(params["messages"], topics)
        if matched_topic is not None:
            if guardrail_store is not None:
                await guardrail_store.record(
                    GuardrailEventRecord(
                        key.team_id,
                        request_id,
                        "topic_blocked",
                        "blocked",
                        {"topic": matched_topic},
                    )
                )
            raise ApiError(
                400, "guardrail_blocked_topic", "Request blocked by team content policy."
            )

        injections = detect_prompt_injection(params["messages"])
        if injections:
            mode = str(key.guardrail_config.get("prompt_injection_mode", "flag"))
            if guardrail_store is not None:
                await guardrail_store.record(
                    GuardrailEventRecord(
                        key.team_id,
                        request_id,
                        "prompt_injection",
                        mode,
                        {"patterns": injections},
                    )
                )
            if mode == "block":
                raise ApiError(
                    400,
                    "guardrail_prompt_injection",
                    "Request blocked by prompt-injection policy.",
                )

        if settings.guardrails_redact_pii and bool(key.guardrail_config.get("redact_pii", True)):
            cleaned_messages, pii_types = redact_messages(params["messages"])
            if pii_types:
                params["messages"] = cleaned_messages
                guardrail_action = "redacted"
                pii_redacted = True
                if guardrail_store is not None:
                    await guardrail_store.record(
                        GuardrailEventRecord(
                            key.team_id,
                            request_id,
                            "pii_redacted",
                            "redacted",
                            {"types": pii_types},
                        )
                    )

    # M4 Semantic & Exact Cache (non-streaming, non-tool, non-chaos, non-dynamic requests).
    cache: SemanticCache | None = getattr(request.app.state, "cache", None)
    cache_control = headers.get("Cache-Control", "").lower()
    tomato_cache = headers.get("X-Tomato-Cache", "").lower()
    dynamic_request = body.user is not None or pii_redacted or ab_assignment is not None
    bypass_read = (
        excluded is not None
        or dynamic_request
        or "no-cache" in cache_control
        or "no-store" in cache_control
        or tomato_cache == "bypass"
    )
    bypass_write = (
        excluded is not None
        or dynamic_request
        or "no-store" in cache_control
        or tomato_cache == "bypass"
    )
    cache_enabled = (
        cache is not None
        and settings.cache_enabled
        and bool(key.guardrail_config.get("cache_enabled", True))
        and not body.stream
        and not needs_tools
    )
    cache_key = ""
    context_hash = ""
    prompt_text = ""
    cache_header: dict[str, str] = {}
    trace_processor = getattr(request.app.state, "trace_processor", None)
    if cache_enabled and cache is not None:
        cache_key, prompt_text = build_cache_key(key.team_id, model, params["messages"], params)
        context_hash = build_context_hash(params["messages"], params)
        if not bypass_read:
            semantic_allowed_for_team = bool(
                key.guardrail_config.get("cache_semantic_enabled", settings.cache_semantic_enabled)
            )
            allow_semantic = semantic_allowed_for_team and (
                body.temperature is None or body.temperature <= 0.3
            )
            threshold = float(
                key.guardrail_config.get(
                    "cache_similarity_threshold", settings.cache_similarity_threshold
                )
            )
            hit = await cache.lookup(
                key.team_id,
                model,
                cache_key,
                prompt_text,
                context_hash=context_hash,
                allow_semantic=allow_semantic,
                threshold=threshold,
            )
            if hit is not None:
                hit_record = RequestRecord(
                    uuid.uuid4(),
                    key.team_id,
                    key.key_id,
                    request_id[:128],
                    False,
                    requested_model=body.model,
                    provider="cache",
                    model=model,
                    cache_hit=True,
                    cache_type=hit.hit_type,
                    guardrail_action=guardrail_action,
                )
                hit_trace = {
                    "provider": "cache",
                    "model": model,
                    "cache_hit": True,
                    "cache_type": hit.hit_type,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                    "cost_inr": Decimal(0),
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                }
                if trace_processor is not None:
                    trace_processor.enqueue(
                        {
                            "kind": "cache_hit",
                            "request_id": request_id,
                            "record": hit_record,
                            "trace": hit_trace,
                        }
                    )
                else:
                    hit_recorder = RequestRecorder(
                        request.app.state.ledger,
                        settings,
                        key,
                        request_id,
                        False,
                        requested_model=body.model,
                        provider="cache",
                        model=model,
                        guardrail_action=guardrail_action,
                    )
                    await hit_recorder.start()
                    await hit_recorder.finish("succeeded", hit_trace)
                resp_headers = {**rate_headers, "X-Tomato-Cache": f"HIT-{hit.hit_type.upper()}"}
                return JSONResponse(hit.response, headers=resp_headers)
        cache_header["X-Tomato-Cache"] = "MISS"

    structlog.get_logger("gateway.chat").info(
        "chat_completion",
        team_id=str(key.team_id),
        provider=provider.name,
        model=model,
        stream=body.stream,
    )
    executor: ResilientExecutor = request.app.state.executor
    if excluded is not None:
        # For this request only. The provider is not called, so its breaker is not touched.
        candidates = [(p, m) for p, m in candidates if p.name != excluded]
        structlog.get_logger("gateway.chat").info("chaos_provider_excluded", provider=excluded)

    if (
        key.budget_inr is not None
        and settings.unpriced_model_policy == "block"
        and candidates
        and not any(price_for(settings, p.name, m) is not None for p, m in candidates)
    ):
        raise ApiError(
            400,
            "unpriced_model_not_allowed",
            "Budget-constrained teams cannot call unpriced models under current policy.",
        )

    recorder = RequestRecorder(
        request.app.state.ledger,
        settings,
        key,
        request_id,
        body.stream,
        requested_model=body.model,
        provider=provider.name,
        model=model,
        guardrail_action=guardrail_action,
    )
    await recorder.start()
    if key.budget_inr is not None or key.token_budget is not None:
        input_tokens = estimate_input_tokens(params)
        output_limit = (
            body.max_completion_tokens or body.max_tokens or settings.default_max_output_tokens
        )
        if "max_completion_tokens" not in params:
            params["max_completion_tokens"] = output_limit
        reserved_tokens = input_tokens + output_limit
        reserved_inr = max_candidate_cost_inr(settings, candidates, input_tokens, output_limit)
        try:
            await recorder.reserve_budget(reserved_inr, reserved_tokens)
        except ApiError:
            await recorder.finish("failed")
            raise
    # Streams that are open but not yet handed to a response, which would close them.
    unowned: list[PrimedStream] = []

    async def open_stream() -> PrimedStream:
        stream = await executor.open_stream(candidates, params, request_id, recorder)
        unowned.append(stream)
        return stream

    needs_schema_validation = guardrails_on and params.get("response_format") is not None
    try:
        if body.stream:
            response = ProviderStreamResponse(
                await run_until_disconnect(request.receive, open_stream),
                include_usage,
                headers=rate_headers,
            )
            unowned.clear()
            if ab_assignment is not None and experiment_store is not None:
                await experiment_store.record_observation(
                    AbObservation(
                        experiment_id=ab_assignment.experiment.id,
                        team_id=key.team_id,
                        request_id=request_id,
                        variant=ab_assignment.variant,
                        provider=recorder.final_provider or provider.name,
                        model=recorder.final_model or model,
                        succeeded=True,
                        latency_ms=round((time.perf_counter() - started) * 1000, 2),
                        total_tokens=0,
                        cost_inr=Decimal(0),
                    )
                )
            return response
        completion = await run_until_disconnect(
            request.receive,
            lambda: executor.complete(
                candidates,
                params,
                request_id,
                recorder,
                finalize_request=not needs_schema_validation,
            ),
        )
        # M5 Output JSON Schema Validation + 1 automatic repair retry.
        if needs_schema_validation:
            content_text = completion.choices[0].message.content if completion.choices else None
            schema_err = validate_json_output(content_text, params["response_format"])
            if schema_err is not None:
                if guardrail_store is not None:
                    await guardrail_store.record(
                        GuardrailEventRecord(
                            key.team_id,
                            request_id,
                            "schema_repaired",
                            "retrying",
                            {"reason": schema_err},
                        )
                    )
                repair_assistant = content_text or ""
                if (
                    guardrails_on
                    and settings.guardrails_redact_pii
                    and bool(key.guardrail_config.get("redact_pii", True))
                    and repair_assistant
                ):
                    repair_assistant, _ = redact_pii(repair_assistant)
                repair_messages = [
                    *params["messages"],
                    {"role": "assistant", "content": repair_assistant},
                    {
                        "role": "user",
                        "content": (
                            f"Your previous output failed JSON validation ({schema_err}). "
                            "Return ONLY valid JSON matching the requested schema."
                        ),
                    },
                ]
                repair_params = {**params, "messages": repair_messages}
                completion = await run_until_disconnect(
                    request.receive,
                    lambda: executor.complete(
                        candidates,
                        repair_params,
                        request_id,
                        recorder,
                        finalize_request=False,
                    ),
                )
                repaired_text = (
                    completion.choices[0].message.content if completion.choices else None
                )
                repaired_err = validate_json_output(repaired_text, params["response_format"])
                if repaired_err is not None:
                    if guardrail_store is not None:
                        await guardrail_store.record(
                            GuardrailEventRecord(
                                key.team_id,
                                request_id,
                                "schema_failed",
                                "blocked",
                                {"reason": repaired_err},
                            )
                        )
                    safe_err, _ = redact_pii(repaired_err)
                    raise ApiError(
                        502,
                        "invalid_structured_output",
                        f"Model output failed JSON validation after repair retry: {safe_err}",
                    )
                recorder.set_trace(guardrail_action="repaired")
            await recorder.finish("succeeded")
    except ClientDisconnected:
        await recorder.finish("interrupted")
        structlog.get_logger("gateway.chat").info("client_disconnected", provider=provider.name)
        # Never delivered. The status is for the request log (499, as nginx uses it).
        return Response(status_code=499)
    except ApiError as error:
        await recorder.finish("failed", {"error_code": error.code})
        if ab_assignment is not None and experiment_store is not None:
            await experiment_store.record_observation(
                AbObservation(
                    experiment_id=ab_assignment.experiment.id,
                    team_id=key.team_id,
                    request_id=request_id,
                    variant=ab_assignment.variant,
                    provider=recorder.final_provider or provider.name,
                    model=recorder.final_model or model,
                    succeeded=False,
                    latency_ms=round((time.perf_counter() - started) * 1000, 2),
                    total_tokens=recorder.total_tokens,
                    cost_inr=recorder.total_cost_inr,
                )
            )
        if trace_processor is not None:
            trace_processor.enqueue(
                {
                    "kind": "telemetry",
                    "request_id": request_id,
                    "ledger_request_id": str(recorder.request_id),
                    "status": "failed",
                    "error_code": error.code,
                }
            )
        raise
    finally:
        for stream in unowned:
            await stream.close()

    total_latency_ms = round((time.perf_counter() - started) * 1000, 2)
    if ab_assignment is not None and experiment_store is not None:
        await experiment_store.record_observation(
            AbObservation(
                experiment_id=ab_assignment.experiment.id,
                team_id=key.team_id,
                request_id=request_id,
                variant=ab_assignment.variant,
                provider=recorder.final_provider or provider.name,
                model=recorder.final_model or model,
                succeeded=True,
                latency_ms=total_latency_ms,
                total_tokens=recorder.total_tokens,
                cost_inr=recorder.total_cost_inr,
            )
        )

    if trace_processor is not None:
        trace_processor.enqueue(
            {
                "kind": "telemetry",
                "request_id": request_id,
                "ledger_request_id": str(recorder.request_id),
                "status": "succeeded",
                "latency_ms": total_latency_ms,
            }
        )
    payload = completion.model_dump(mode="json", exclude_unset=True)
    if experiment_store is not None and excluded is None:
        shadow_policy = await experiment_store.active_shadow_for_team(key.team_id)
        final_prov = recorder.final_provider or provider.name
        final_mod = recorder.final_model or model
        if (
            shadow_policy is not None
            and secrets.randbelow(100) < shadow_policy.sample_rate_pct
            and (shadow_policy.candidate_provider, shadow_policy.candidate_model)
            != (final_prov, final_mod)
            and registry.get(shadow_policy.candidate_provider) is not None
        ):
            primary_text = (
                (completion.choices[0].message.content or "") if completion.choices else ""
            )
            tasks: set[asyncio.Task[None]] | None = getattr(request.app.state, "shadow_tasks", None)
            shadow_task = asyncio.create_task(
                execute_shadow_call(
                    store=experiment_store,
                    registry=registry,
                    settings=settings,
                    policy=shadow_policy,
                    team_id=key.team_id,
                    request_id=request_id,
                    primary_provider=final_prov,
                    primary_model=final_mod,
                    primary_latency_ms=total_latency_ms,
                    primary_cost_inr=recorder.total_cost_inr,
                    primary_text=primary_text,
                    params=params,
                )
            )
            if tasks is not None:
                tasks.add(shadow_task)
                shadow_task.add_done_callback(tasks.discard)
    if cache_enabled and cache is not None and not bypass_write:
        _, resp_pii = redact_value(payload)
        if resp_pii:
            bypass_write = True
            if guardrail_store is not None:
                await guardrail_store.record(
                    GuardrailEventRecord(
                        key.team_id,
                        request_id,
                        "pii_cache_bypass",
                        "bypassed",
                        {"types": resp_pii},
                    )
                )
    if cache_enabled and cache is not None and not bypass_write:
        ttl = int(key.guardrail_config.get("cache_ttl_seconds", settings.cache_ttl_seconds))
        await cache.store(
            key.team_id,
            model,
            cache_key,
            prompt_text,
            payload,
            ttl,
            context_hash=context_hash,
        )
    merged_headers = {**rate_headers, **cache_header}
    return JSONResponse(payload, headers=merged_headers or None)
