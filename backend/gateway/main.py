"""Application factory. Run with: uvicorn gateway.main:create_app --factory"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from gateway import (
    __version__,
    admin,
    chat,
    control_auth,
    evaluation,
    experiments,
    health,
    mcp_server,
    prompts,
    providers,
    refund_agent,
    tracing,
    usage,
)
from gateway.cache import HybridSemanticCache
from gateway.config import Settings, get_settings
from gateway.control_auth import SqlUserStore, bootstrap_admin_user
from gateway.db import SqlTeamStore
from gateway.dependencies import create_engine, create_redis, postgres_check, redis_check
from gateway.errors import UnhandledJsonMiddleware, install_error_handlers
from gateway.execution import ResilientExecutor
from gateway.experiments import SqlExperimentStore
from gateway.guardrails import SqlGuardrailStore
from gateway.limits import BodyLimitMiddleware
from gateway.logging import RequestContextMiddleware, configure_logging
from gateway.mcp_server import SqlMcpAnalyticsStore
from gateway.providers import build_registry, load_provider_overrides
from gateway.ratelimit import RedisRateLimiter
from gateway.tracing import TraceProcessor
from gateway.usage import ReservationReaper, SqlUsageLedger


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Neither client connects here, so the service starts while a dependency
        # is down and reports that through /health/ready.
        engine = create_engine(settings)
        redis = create_redis(settings)
        provider_registry = build_registry(settings)
        user_store = SqlUserStore(engine)
        ledger = SqlUsageLedger(engine)
        trace_processor = TraceProcessor(ledger=ledger)
        trace_processor.start()
        reservation_reaper = ReservationReaper(
            ledger=ledger, interval_seconds=settings.reservation_reap_interval_seconds
        )
        reservation_reaper.start()
        await load_provider_overrides(provider_registry, settings, engine)
        app.state.engine = engine
        app.state.store = SqlTeamStore(engine)
        app.state.ledger = ledger
        app.state.user_store = user_store
        app.state.providers = provider_registry
        app.state.executor = ResilientExecutor(
            settings.provider_timeout_seconds, settings.request_deadline_seconds
        )
        app.state.redis = redis
        app.state.rate_limiter = RedisRateLimiter(
            redis,
            settings.dependency_timeout_seconds,
            settings.rate_limit_fail_mode,
            settings.rate_limit_degraded_cap,
        )
        app.state.cache = HybridSemanticCache(engine, redis, settings.dependency_timeout_seconds)
        app.state.guardrails = SqlGuardrailStore(engine)
        app.state.experiment_store = SqlExperimentStore(engine)
        app.state.mcp_store = SqlMcpAnalyticsStore(engine)
        shadow_tasks: set[asyncio.Task[None]] = set()
        app.state.shadow_tasks = shadow_tasks
        app.state.trace_processor = trace_processor
        app.state.reservation_reaper = reservation_reaper
        app.state.checks = {"postgres": postgres_check(engine), "redis": redis_check(redis)}
        await bootstrap_admin_user(settings, user_store)
        try:
            yield
        finally:
            pending_shadow = list(app.state.shadow_tasks)
            for task in pending_shadow:
                task.cancel()
            if pending_shadow:
                await asyncio.gather(*pending_shadow, return_exceptions=True)
            await reservation_reaper.stop()
            await trace_processor.stop()
            await provider_registry.aclose()
            await redis.aclose()
            await engine.dispose()

    production = settings.environment == "production"
    app = FastAPI(
        title="Tomato AI Gateway",
        version=__version__,
        lifespan=lifespan,
        docs_url=None if production else "/docs",
        redoc_url=None,
        openapi_url=None if production else "/openapi.json",
    )
    app.state.settings = settings
    # Inside-out order: UnhandledJsonMiddleware & BodyLimitMiddleware sit inside CORSMiddleware
    # so even 413/500 responses preserve CORS headers; RequestContextMiddleware stays outermost.
    app.add_middleware(UnhandledJsonMiddleware)
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if not production and not origins:
        origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["*"],
            expose_headers=[
                "X-Request-ID",
                "X-Tomato-Cache",
                "X-Tomato-AB-Variant",
                "X-RateLimit-Limit",
                "X-RateLimit-Remaining",
                "Retry-After",
            ],
        )
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(providers.router)
    app.include_router(chat.router)
    app.include_router(usage.router)
    app.include_router(control_auth.router)
    app.include_router(tracing.router)
    app.include_router(prompts.router)
    app.include_router(admin.router)
    app.include_router(experiments.router)
    app.include_router(mcp_server.router)
    app.include_router(refund_agent.router)
    if settings.eval_hooks_enabled:
        app.include_router(evaluation.router)
    return app
