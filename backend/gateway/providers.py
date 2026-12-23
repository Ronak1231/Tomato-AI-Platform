"""Adapters for OpenAI-compatible providers. Retries and fallback are in gateway.execution."""

import math
import time
from typing import Annotated, Any

import httpx2
import openai
import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Depends, Request
from openai import AsyncOpenAI, AsyncStream
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.auth import authenticate
from gateway.config import RouteCatalogEntry, Settings
from gateway.db import KeyRecord
from gateway.errors import ApiError
from gateway.ratelimit import enforce_rate_limit
from gateway.resilience import InvalidResponseError
from gateway.schemas import EmbeddingRequest
from gateway.usage import Outcome, RequestRecorder, Tokens, max_candidate_cost_inr, price_for


def normalize_error(error: Exception) -> ApiError:
    """Maps any provider failure to a safe error. Provider messages are dropped."""
    if isinstance(error, (openai.APITimeoutError, httpx2.TimeoutException, TimeoutError)):
        return ApiError(504, "provider_timeout", "The provider did not respond in time.")
    if isinstance(error, openai.RateLimitError):
        return ApiError(503, "provider_rate_limited", "The provider is rate limiting requests.")
    # By status code, as classify does: not every APIStatusError is a status subclass.
    if isinstance(error, openai.APIStatusError) and error.status_code in (400, 422):
        return ApiError(400, "provider_rejected_request", "The provider rejected the request.")
    return ApiError(502, "provider_error", "The provider request failed.")


def uses_tools(params: dict[str, Any]) -> bool:
    """Whether a request needs a model that handles tools, now or in its history."""
    if any(name in params for name in ("tools", "tool_choice", "parallel_tool_calls")):
        return True
    return any(
        message["role"] == "tool" or message.get("tool_calls") is not None
        for message in params["messages"]
    )


class Provider:
    def __init__(self, name: str, client: AsyncOpenAI, models: list[str]) -> None:
        self.name = name
        self.client = client
        self.models = models

    def prepare(self, params: dict[str, Any]) -> dict[str, Any]:
        return params

    async def complete(self, params: dict[str, Any], request_id: str) -> ChatCompletion:
        result: ChatCompletion = await self.client.chat.completions.create(
            **self.prepare(params), stream=False, extra_headers={"X-Request-ID": request_id}
        )
        # The SDK does not validate: a 200 with another body still comes back.
        if not isinstance(result, ChatCompletion) or not result.choices:
            raise InvalidResponseError(result)
        return result

    async def stream(
        self, params: dict[str, Any], request_id: str
    ) -> AsyncStream[ChatCompletionChunk]:
        result: AsyncStream[ChatCompletionChunk] = await self.client.chat.completions.create(
            **self.prepare(params), stream=True, extra_headers={"X-Request-ID": request_id}
        )
        return result

    async def aclose(self) -> None:
        await self.client.close()


class GroqProvider(Provider):
    def prepare(self, params: dict[str, Any]) -> dict[str, Any]:
        # Groq has no "developer" role; "system" means the same thing there.
        messages = [
            {**message, "role": "system"} if message["role"] == "developer" else message
            for message in params["messages"]
        ]
        return {**params, "messages": messages}


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, Provider] = {}

    def register(self, provider: Provider) -> None:
        if provider.name in self._providers:
            raise ValueError(f"provider {provider.name} is already registered")
        self._providers[provider.name] = provider

    def unregister(self, name: str) -> Provider | None:
        return self._providers.pop(name, None)

    def replace(self, provider: Provider) -> Provider | None:
        old = self._providers.get(provider.name)
        self._providers[provider.name] = provider
        return old

    def get(self, name: str) -> Provider | None:
        return self._providers.get(name)

    def names(self) -> list[str]:
        return list(self._providers)

    def resolve(
        self,
        model: str,
        team_provider: str | None,
        team_model: str | None,
        settings: Settings,
    ) -> tuple[Provider, str]:
        """A configured model goes to its provider; "auto" and unknown names to the default."""
        default = team_provider or settings.default_provider or next(iter(self._providers), None)
        if model != "auto":
            matches = [p for p in self._providers.values() if model in p.models]
            if matches:
                return next((p for p in matches if p.name == default), matches[0]), model
        provider = self.get(default) if default else None
        if provider is None:
            raise ApiError(503, "provider_unavailable", "The default provider is not configured.")
        chosen = team_model
        if chosen is None and default == (settings.default_provider or self.names()[0]):
            chosen = settings.default_model
        chosen = chosen or provider.models[0]
        if chosen not in provider.models:
            raise ApiError(503, "model_unavailable", "The default model is not configured.")
        return provider, chosen

    def fallbacks(
        self,
        primary: Provider,
        model: str,
        needs_tools: bool,
        settings: Settings,
    ) -> list[tuple[Provider, str]]:
        """The other providers that may take over, in registration order, with their model.

        The same model if the provider lists it, else the target configured for it in
        fallback_models. A tool request also needs that entry to declare tools for the
        chosen model, even when the name is the same. Other providers are left out.
        """
        targets = settings.fallback_models.get(model, {})
        candidates: list[tuple[Provider, str]] = []
        for provider in self._providers.values():
            if provider is primary:
                continue
            target = targets.get(provider.name)
            declared = target is not None and target.tools
            same_declared = target is not None and target.model == model and target.tools
            if model in provider.models and (not needs_tools or same_declared):
                candidates.append((provider, model))
            elif target and target.model in provider.models and (declared or not needs_tools):
                candidates.append((provider, target.model))
        return candidates

    async def aclose(self) -> None:
        for provider in self._providers.values():
            await provider.aclose()


def build_registry(settings: Settings) -> ProviderRegistry:
    registry = ProviderRegistry()
    specs = (
        (
            Provider,
            "openai",
            settings.openai_enabled,
            settings.openai_api_key,
            settings.openai_base_url,
            settings.openai_models,
        ),
        (
            GroqProvider,
            "groq",
            settings.groq_enabled,
            settings.groq_api_key,
            settings.groq_base_url,
            settings.groq_models,
        ),
        (
            Provider,
            "anthropic",
            settings.anthropic_enabled,
            settings.anthropic_api_key,
            settings.anthropic_base_url,
            settings.anthropic_models,
        ),
        (
            Provider,
            "gemini",
            settings.gemini_enabled,
            settings.gemini_api_key,
            settings.gemini_base_url,
            settings.gemini_models,
        ),
        (
            Provider,
            "mistral",
            settings.mistral_enabled,
            settings.mistral_api_key,
            settings.mistral_base_url,
            settings.mistral_models,
        ),
    )
    for cls, name, enabled, key, base_url, models in specs:
        if not enabled or key is None:
            continue
        names = [m.strip() for m in models.split(",") if m.strip()]
        if not names:
            structlog.get_logger("gateway.providers").warning(
                "provider_skipped_no_models", provider=name
            )
            continue
        client = AsyncOpenAI(
            api_key=key.get_secret_value(),
            base_url=base_url,
            timeout=settings.provider_timeout_seconds,
            max_retries=0,
        )
        registry.register(cls(name, client, names))
    return registry


async def apply_provider_overrides(
    registry: ProviderRegistry,
    settings: Settings,
    rows: list[Any],
) -> None:
    """Applies persisted provider_configs overrides onto the active runtime registry."""
    cls_map: dict[str, type[Provider]] = {"groq": GroqProvider}
    for row in rows:
        name = str(row["provider"])
        key = getattr(settings, f"{name}_api_key", None)
        is_enabled = bool(row["is_enabled"])
        base_url = str(row["base_url"] or getattr(settings, f"{name}_base_url", ""))
        models = [str(m).strip() for m in (row["models"] or []) if str(m).strip()]

        catalog_raw = row.get("catalog") or {}
        if isinstance(catalog_raw, dict) and catalog_raw:
            parsed_catalog: dict[str, RouteCatalogEntry] = {}
            for model_id, entry_data in catalog_raw.items():
                if isinstance(entry_data, dict):
                    parsed_catalog[str(model_id)] = RouteCatalogEntry.model_validate(entry_data)
            settings.route_catalog[name] = parsed_catalog

        if not is_enabled or key is None or not models:
            removed = registry.unregister(name)
            if removed is not None:
                await removed.aclose()
            continue

        validated_url = Settings.remote_providers_require_https(base_url)
        client = AsyncOpenAI(
            api_key=key.get_secret_value(),
            base_url=validated_url,
            timeout=settings.provider_timeout_seconds,
            max_retries=0,
        )
        provider_cls = cls_map.get(name, Provider)
        old = registry.replace(provider_cls(name, client, models))
        if old is not None:
            await old.aclose()


async def load_provider_overrides(
    registry: ProviderRegistry,
    settings: Settings,
    engine: AsyncEngine,
) -> None:
    """Loads persisted provider overrides from PostgreSQL best-effort."""
    from gateway.admin import provider_configs

    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(sa.select(provider_configs))).mappings().all()
        await apply_provider_overrides(registry, settings, list(rows))
    except Exception as error:
        structlog.get_logger("gateway.providers").warning(
            "provider_overrides_not_loaded", error_type=type(error).__name__
        )


router = APIRouter(tags=["openai"])


@router.get("/v1/models")
async def list_models(
    request: Request,
    _: Annotated[KeyRecord, Depends(authenticate)],
) -> dict[str, Any]:
    """OpenAI-compatible model catalog across registered providers."""
    registry: ProviderRegistry = request.app.state.providers
    now = int(time.time())
    data: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in registry.names():
        provider = registry.get(name)
        if provider is None:
            continue
        for model_id in provider.models:
            if model_id in seen:
                continue
            seen.add(model_id)
            data.append(
                {
                    "id": model_id,
                    "object": "model",
                    "created": now,
                    "owned_by": provider.name,
                }
            )
    return {"object": "list", "data": data}


@router.post("/v1/embeddings")
async def create_embeddings(
    body: EmbeddingRequest,
    request: Request,
    key: Annotated[KeyRecord, Depends(authenticate)],
) -> dict[str, Any]:
    """OpenAI-compatible local 128-dim embeddings with rate-limit & budget accounting."""
    from gateway.cache import compute_embedding

    rate_headers = await enforce_rate_limit(
        request, key, scope="embeddings", fail_policy="degraded_local"
    )
    settings: Settings = request.app.state.settings
    texts = [body.input] if isinstance(body.input, str) else body.input
    token_estimate = sum(max(1, math.ceil(len(t) / 3)) for t in texts)
    if (
        key.budget_inr is not None
        and settings.unpriced_model_policy == "block"
        and price_for(settings, "local", body.model) is None
    ):
        raise ApiError(
            400,
            "unpriced_model_not_allowed",
            "Budget-constrained teams cannot call unpriced embedding models.",
        )

    request_id = str(structlog.contextvars.get_contextvars().get("request_id", ""))
    recorder = RequestRecorder(
        request.app.state.ledger,
        settings,
        key,
        request_id,
        False,
        requested_model=body.model,
        provider="local",
        model=body.model,
    )
    await recorder.start()
    if key.budget_inr is not None or key.token_budget is not None:
        reserved_inr = max_candidate_cost_inr(settings, [("local", body.model)], token_estimate, 0)
        try:
            await recorder.reserve_budget(reserved_inr, token_estimate)
        except ApiError:
            await recorder.finish("failed")
            raise

    attempt = await recorder.begin("local", body.model, 1)
    items = [
        {"object": "embedding", "index": i, "embedding": compute_embedding(text)}
        for i, text in enumerate(texts)
    ]
    tokens = Tokens(token_estimate, 0, token_estimate)
    catalog_price = price_for(settings, "local", body.model)
    price = catalog_price or (
        price_for(settings, "local", body.model, allow_fallback=True)
        if key.budget_inr is not None
        else None
    )
    cost = price.cost(token_estimate, 0) if price is not None else None
    basis = (
        "provider_usage"
        if catalog_price is not None
        else ("estimated" if cost is not None else "unknown")
    )
    await recorder.settle(
        attempt._attempt.id, Outcome("succeeded", basis, tokens, cost, None, body.model)
    )
    recorder.add_attempt_totals(tokens, cost)
    await recorder.finish("succeeded")
    del rate_headers
    return {
        "object": "list",
        "data": items,
        "model": body.model,
        "usage": {"prompt_tokens": token_estimate, "total_tokens": token_estimate},
    }
