"""Alembic refuses a remote database unless the run names its host. Nothing connects."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from gateway import dependencies
from gateway.config import Settings, get_settings

ALEMBIC_INI = Path(__file__).parents[2] / "alembic.ini"
REMOTE = "ep-example.neon.invalid"


class Reached(Exception):
    """The guard let the migration through to the database engine."""


@pytest.fixture(autouse=True)
def no_database(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def stop(settings: Settings) -> None:
        raise Reached

    monkeypatch.setattr(dependencies, "create_engine", stop)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("TAP_POSTGRES_PASSWORD", "unit-test-only")
    monkeypatch.setenv("TAP_REDIS_PASSWORD", "unit-test-only")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def upgrade() -> None:
    command.upgrade(Config(str(ALEMBIC_INI)), "head")


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "postgres"])
def test_local_database_is_accepted(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.setenv("TAP_POSTGRES_HOST", host)
    with pytest.raises(Reached):
        upgrade()


def test_remote_database_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAP_POSTGRES_HOST", REMOTE)
    with pytest.raises(SystemExit, match="Refusing"):
        upgrade()
    with pytest.raises(SystemExit, match="Refusing"):
        command.downgrade(Config(str(ALEMBIC_INI)), "base")


@pytest.mark.parametrize("value", ["1", "true", "other.neon.invalid"])
def test_opt_in_must_name_the_host(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("TAP_POSTGRES_HOST", REMOTE)
    monkeypatch.setenv("TAP_ALLOW_REMOTE_MIGRATION", value)
    with pytest.raises(SystemExit, match="Refusing"):
        upgrade()


def test_explicit_opt_in_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAP_POSTGRES_HOST", REMOTE)
    monkeypatch.setenv("TAP_ALLOW_REMOTE_MIGRATION", REMOTE)
    with pytest.raises(Reached):
        upgrade()


def test_env_file_cannot_opt_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"TAP_POSTGRES_HOST={REMOTE}\nTAP_ALLOW_REMOTE_MIGRATION={REMOTE}\n")
    monkeypatch.setitem(Settings.model_config, "env_file", env)
    with pytest.raises(SystemExit, match="Refusing"):
        upgrade()
