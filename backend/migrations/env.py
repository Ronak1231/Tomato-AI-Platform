"""Alembic environment. The database URL comes from the gateway settings."""

import asyncio

from alembic import context
from sqlalchemy import Connection

from gateway.config import Settings, get_settings
from gateway.dependencies import create_engine
from gateway.migration_guard import require_migration_allowed


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()


async def main(settings: Settings) -> None:
    engine = create_engine(settings)
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) migrations are not supported.")
settings = get_settings()
require_migration_allowed(settings.postgres_host)
asyncio.run(main(settings))
