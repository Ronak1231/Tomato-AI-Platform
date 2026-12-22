"""Alembic environment. The database URL comes from the gateway settings."""

import asyncio

from alembic import context
from sqlalchemy import Connection

from gateway.config import get_settings
from gateway.dependencies import create_engine


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()


async def main() -> None:
    engine = create_engine(get_settings())
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) migrations are not supported.")
asyncio.run(main())
