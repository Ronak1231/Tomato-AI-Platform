"""Adapters for OpenAI-compatible providers. Retries and fallback are in gateway.execution."""

import time
from typing import Annotated, Any

import httpx2
import openai
import structlog
from fastapi import APIRouter, Depends, Request
from openai import AsyncOpenAI, AsyncStream
from openai.types.chat import ChatCompletion, ChatCompletionChunk

from gateway.auth import authenticate
from gateway.config import Settings
from gateway.db import KeyRecord
from gateway.errors import ApiError
from gateway.resilience import InvalidResponseError
from gateway.schemas import EmbeddingRequest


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
    _: Annotated[KeyRecord, Depends(authenticate)],
) -> dict[str, Any]:
    """OpenAI-compatible embeddings endpoint using deterministic 128-dim vectors."""
    from gateway.cache import compute_embedding

    texts = [body.input] if isinstance(body.input, str) else body.input
    items = [
        {"object": "embedding", "index": i, "embedding": compute_embedding(text)}
        for i, text in enumerate(texts)
    ]
    token_estimate = sum(max(1, len(t.split())) for t in texts)
    return {
        "object": "list",
        "data": items,
        "model": body.model,
        "usage": {"prompt_tokens": token_estimate, "total_tokens": token_estimate},
    }
