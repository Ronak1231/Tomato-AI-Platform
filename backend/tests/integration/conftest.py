"""Stops integration tests from touching anything but the disposable test stack.

These tests run migrations. Start the stack with deploy/compose.test.yaml.
"""

import asyncio
import os

import pytest
from sqlalchemy import text

from gateway.config import Settings, get_settings
from gateway.dependencies import create_engine

LOOPBACK = "127.0.0.1"
TEST_DATABASE = "tap_test"
TEST_ROLE = "tap_test_runner"
TEST_STACK = "tap-test"

# A table, not a custom setting: a session can override a setting. The table is created
# only by deploy/test-db-identity.sql.
IDENTITY = text(
    "SELECT current_database(), current_user, session_user, (SELECT name FROM tap_identity.stack)"
)


async def server_identity(settings: Settings) -> tuple[str, ...]:
    engine = create_engine(settings)
    try:
        async with engine.connect() as connection:
            return tuple((await connection.execute(IDENTITY)).one())
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def disposable_stack_only(monkeypatch: pytest.MonkeyPatch) -> None:
    # The project .env may point at real services, for Alembic too.
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    get_settings.cache_clear()
    if os.environ.get("TAP_TEST_DISPOSABLE") != "1":
        pytest.fail("Refusing to run: set TAP_TEST_DISPOSABLE=1 for a throwaway stack only.")
    settings = get_settings()
    safe = (
        settings.postgres_host == LOOPBACK
        and settings.redis_host == LOOPBACK
        and settings.postgres_port == 55432
        and settings.redis_port == 56379
        and settings.postgres_db == TEST_DATABASE
        and settings.postgres_user == TEST_ROLE
    )
    if not safe:
        pytest.fail("Refusing to run: the TAP_* settings are not the disposable test stack.")
    # Settings alone cannot tell a test server from a tunnel to another one. Ask the server.
    try:
        identity = asyncio.run(server_identity(settings))
    except Exception as error:
        # The type only: driver messages can include connection details.
        pytest.fail(f"Refusing to run: identity check failed ({type(error).__name__}).")
    if identity != (TEST_DATABASE, TEST_ROLE, TEST_ROLE, TEST_STACK):
        pytest.fail("Refusing to run: the server is not the disposable test stack.")
