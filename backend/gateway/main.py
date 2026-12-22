"""Application factory. Run with: uvicorn gateway.main:create_app --factory"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from gateway import __version__, health
from gateway.config import Settings, get_settings
from gateway.dependencies import create_engine, create_redis, postgres_check, redis_check
from gateway.logging import RequestContextMiddleware, configure_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Neither client connects here, so the service starts while a dependency
        # is down and reports that through /health/ready.
        engine = create_engine(settings)
        redis = create_redis(settings)
        app.state.engine = engine
        app.state.redis = redis
        app.state.checks = {"postgres": postgres_check(engine), "redis": redis_check(redis)}
        try:
            yield
        finally:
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
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health.router)
    return app
