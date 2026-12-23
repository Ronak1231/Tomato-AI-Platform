import os

import pytest
from fakes import MemoryLedger

from gateway.cache import MemorySemanticCache
from gateway.control_auth import MemoryUserStore
from gateway.experiments import MemoryExperimentStore
from gateway.guardrails import MemoryGuardrailStore


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests must not depend on TAP_* variables set in the shell."""
    for name in list(os.environ):
        if name.startswith("TAP_"):
            monkeypatch.delenv(name)
    # Keep pre-M4 unit tests uncached unless a test explicitly enables cache.
    monkeypatch.setenv("TAP_CACHE_ENABLED", "false")


@pytest.fixture(autouse=True)
def ledger(monkeypatch: pytest.MonkeyPatch) -> MemoryLedger:
    """Every app built in a unit test records usage in memory."""
    memory = MemoryLedger()
    monkeypatch.setattr("gateway.main.SqlUsageLedger", lambda _: memory)
    return memory


@pytest.fixture(autouse=True)
def cache(monkeypatch: pytest.MonkeyPatch) -> MemorySemanticCache:
    """Every app built in a unit test uses an in-memory semantic cache."""
    memory = MemorySemanticCache()
    monkeypatch.setattr("gateway.main.HybridSemanticCache", lambda *_args, **_kwargs: memory)
    return memory


@pytest.fixture(autouse=True)
def guardrails(monkeypatch: pytest.MonkeyPatch) -> MemoryGuardrailStore:
    """Every app built in a unit test records guardrail events in memory."""
    memory = MemoryGuardrailStore()
    monkeypatch.setattr("gateway.main.SqlGuardrailStore", lambda _: memory)
    return memory


@pytest.fixture(autouse=True)
def user_store(monkeypatch: pytest.MonkeyPatch) -> MemoryUserStore:
    """Every app built in a unit test uses an in-memory user store."""
    memory = MemoryUserStore()
    monkeypatch.setattr("gateway.main.SqlUserStore", lambda _: memory)
    return memory


@pytest.fixture(autouse=True)
def experiment_store(monkeypatch: pytest.MonkeyPatch) -> MemoryExperimentStore:
    """Every app built in a unit test uses an in-memory experiment & shadow store."""
    memory = MemoryExperimentStore()
    monkeypatch.setattr("gateway.main.SqlExperimentStore", lambda _: memory)
    return memory


@pytest.fixture(autouse=True)
def no_startup_db_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests must not attempt real Postgres/Redis connections during lifespan startup."""

    async def _noop(*_args: object, **_kwargs: object) -> None:
        return None

    class _NoopReaper:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

    monkeypatch.setattr("gateway.main.load_provider_overrides", _noop)
    monkeypatch.setattr("gateway.main.ReservationReaper", _NoopReaper)
