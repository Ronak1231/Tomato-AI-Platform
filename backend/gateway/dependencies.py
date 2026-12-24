"""Connections to PostgreSQL and Redis, and their health checks."""

import asyncio
from collections.abc import Awaitable, Callable

import structlog
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from gateway.config import Settings

Check = Callable[[], Awaitable[None]]


def create_engine(settings: Settings) -> AsyncEngine:
    connect_args: dict[str, object] = {
        "timeout": settings.dependency_timeout_seconds,
        "ssl": settings.postgres_ssl(),
        # Neon's -pooler runs PgBouncer in transaction mode, which rejects
        # asyncpg's per-connection prepared statement cache.
        "statement_cache_size": 0,
    }
    return create_async_engine(
        settings.database_url(),
        pool_pre_ping=False,
        pool_size=5,
        max_overflow=5,
        pool_recycle=120,
        hide_parameters=True,  # keeps values such as key hashes out of errors
        connect_args=connect_args,
    )


def create_redis(settings: Settings) -> Redis:
    ca_file = settings.redis_ca_file
    return Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        username=settings.redis_username,
        password=settings.redis_password.get_secret_value(),
        ssl=settings.use_redis_tls,
        ssl_cert_reqs="required",
        ssl_check_hostname=True,
        ssl_ca_certs=str(ca_file) if ca_file else None,
        socket_connect_timeout=settings.dependency_timeout_seconds,
        socket_timeout=settings.dependency_timeout_seconds,
        # One immediate retry covers a dropped idle connection. More would hide the
        # real error (such as a bad certificate) behind a timeout.
        retry=Retry(NoBackoff(), 1),
    )


def postgres_check(engine: AsyncEngine) -> Check:
    async def check() -> None:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    return check


def redis_check(redis: Redis) -> Check:
    async def check() -> None:
        await redis.ping()

    return check


async def run_checks(checks: dict[str, Check], timeout_seconds: float) -> dict[str, bool]:
    """Run all checks concurrently. A failure or timeout marks only that dependency."""

    async def run(name: str, check: Check) -> bool:
        try:
            async with asyncio.timeout(timeout_seconds):
                await check()
        except Exception as error:
            # The type only: driver messages can include connection details.
            structlog.get_logger("gateway.health").warning(
                "dependency_unavailable", dependency=name, error_type=type(error).__name__
            )
            return False
        return True

    results = await asyncio.gather(*(run(name, check) for name, check in checks.items()))
    return dict(zip(checks, results, strict=True))
