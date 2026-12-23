"""The usage ledger and migration 0004 against a real PostgreSQL. No provider calls."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.auth import new_team
from gateway.config import Settings, get_settings
from gateway.db import KeyRecord, SqlTeamStore, teams
from gateway.dependencies import create_engine
from gateway.usage import (
    AttemptRecord,
    Outcome,
    Price,
    RequestRecord,
    SqlUsageLedger,
    Tokens,
    usage_attempts,
    usage_requests,
)

pytestmark = pytest.mark.integration

ALEMBIC_INI = Path(__file__).parents[2] / "alembic.ini"
PEPPER = "integration-pepper-" + "x" * 32
PRICE = Price(Decimal("5"), Decimal("10"))


@pytest.fixture
def settings() -> Settings:
    command.upgrade(Config(str(ALEMBIC_INI)), "head")
    return get_settings().model_copy(update={"api_key_pepper": SecretStr(PEPPER)})


@pytest.fixture
async def engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(settings)
    yield engine
    await engine.dispose()


async def new_key(settings: Settings, engine: AsyncEngine) -> KeyRecord:
    _, team = new_team(settings, "ledger-test")
    store = SqlTeamStore(engine)
    await store.create_team(team)
    key = await store.find_key(team.key_prefix)
    assert key is not None
    return key


def request_for(key: KeyRecord) -> RequestRecord:
    return RequestRecord(uuid.uuid4(), key.team_id, key.key_id, "req-1", False)


def attempt_for(
    request: RequestRecord, price: Price | None = PRICE, number: int = 1
) -> AttemptRecord:
    return AttemptRecord(
        uuid.uuid4(),
        request.id,
        request.team_id,
        number,
        "openai",
        "m-openai",
        price,
        date(2026, 12, 1),
    )


async def reserved(
    settings: Settings, engine: AsyncEngine, price: Price | None = PRICE
) -> tuple[SqlUsageLedger, RequestRecord, AttemptRecord]:
    ledger = SqlUsageLedger(engine)
    request = request_for(await new_key(settings, engine))
    attempt = attempt_for(request, price)
    await ledger.create_request(request)
    await ledger.reserve_attempt(attempt)
    return ledger, request, attempt


async def row(engine: AsyncEngine, table: sa.Table, row_id: uuid.UUID) -> Any:
    async with engine.connect() as connection:
        query = sa.select(table).where(table.c.id == row_id)
        return (await connection.execute(query)).mappings().one()


async def execute(engine: AsyncEngine, statement: sa.Executable) -> None:
    async with engine.begin() as connection:
        await connection.execute(statement)


async def test_a_settled_attempt_is_read_back_exactly(
    settings: Settings, engine: AsyncEngine
) -> None:
    ledger, request, attempt = await reserved(settings, engine)
    assert await ledger.mark_dispatched(attempt.id)
    cost = Decimal("0.0000000001")
    outcome = Outcome("succeeded", "provider_usage", Tokens(3, 2, 5), cost, None, "m-1")
    assert await ledger.finish_attempt(attempt.id, outcome)
    await ledger.finish_request(request.id, "succeeded")

    stored = await row(engine, usage_attempts, attempt.id)
    assert (stored["status"], stored["cost_basis"]) == ("succeeded", "provider_usage")
    assert (stored["input_tokens"], stored["output_tokens"], stored["total_tokens"]) == (3, 2, 5)
    assert stored["cost_inr"] == cost and stored["input_inr_per_mtok"] == Decimal("5")
    assert stored["budget_month"] == date(2026, 12, 1) and stored["reported_model"] == "m-1"
    assert stored["dispatched_at"] and stored["completed_at"]
    assert (await row(engine, usage_requests, request.id))["status"] == "succeeded"


async def test_the_smallest_and_largest_prices_keep_their_precision(
    settings: Settings, engine: AsyncEngine
) -> None:
    price = Price(Decimal("0.00000001"), Decimal("1000000"))
    _, _, attempt = await reserved(settings, engine, price)
    stored = await row(engine, usage_attempts, attempt.id)
    assert stored["input_inr_per_mtok"] == price.input_inr_per_mtok
    assert stored["output_inr_per_mtok"] == price.output_inr_per_mtok


async def test_settlement_happens_once(settings: Settings, engine: AsyncEngine) -> None:
    ledger, request, attempt = await reserved(settings, engine)
    first = Outcome("succeeded", "provider_usage", Tokens(3, 2, 5), Decimal(1))
    second = Outcome("failed", "unknown")
    results = await asyncio.gather(
        ledger.finish_attempt(attempt.id, first), ledger.finish_attempt(attempt.id, second)
    )
    assert sorted(results) == [False, True]
    settled = dict(await row(engine, usage_attempts, attempt.id))
    assert not await ledger.finish_attempt(attempt.id, second)
    assert not await ledger.mark_dispatched(attempt.id)
    assert dict(await row(engine, usage_attempts, attempt.id)) == settled

    await ledger.finish_request(request.id, "interrupted")
    await ledger.finish_request(request.id, "succeeded")
    assert (await row(engine, usage_requests, request.id))["status"] == "interrupted"


@pytest.mark.parametrize(
    "outcome",
    [
        Outcome("failed", "unknown"),
        Outcome("succeeded", "unknown", Tokens(3, 2, 5)),  # tokens without a price
        Outcome("interrupted", "estimated", None, Decimal("1.5")),
        Outcome("released", "not_billed", None, Decimal(0)),
    ],
)
async def test_legitimate_outcomes_are_accepted(
    settings: Settings, engine: AsyncEngine, outcome: Outcome
) -> None:
    ledger, _, attempt = await reserved(settings, engine, price=None)
    assert await ledger.finish_attempt(attempt.id, outcome)
    stored = await row(engine, usage_attempts, attempt.id)
    assert (stored["cost_basis"], stored["cost_inr"]) == (outcome.cost_basis, outcome.cost_inr)


@pytest.mark.parametrize(
    "values",
    [
        {"status": "done"},
        {"cost_basis": "guessed", "cost_inr": Decimal(1)},
        {"cost_basis": "unknown", "cost_inr": Decimal(0)},
        {"cost_basis": "estimated"},
        {"cost_basis": "not_billed", "cost_inr": Decimal(1)},
        {"cost_basis": "estimated", "cost_inr": Decimal(-1)},
        {"input_tokens": -1},
        {"output_tokens": -1},
        {"total_tokens": -1},
        {"input_inr_per_mtok": Decimal(-1)},
        {"output_inr_per_mtok": Decimal(1000001)},
        {"input_inr_per_mtok": None},
        {"attempt_number": 0},
        {"budget_month": date(2026, 12, 2)},
    ],
)
async def test_the_database_rejects_bad_attempts(
    settings: Settings, engine: AsyncEngine, values: dict[str, Any]
) -> None:
    _, _, attempt = await reserved(settings, engine)
    statement = usage_attempts.update().where(usage_attempts.c.id == attempt.id).values(values)
    with pytest.raises(IntegrityError):
        await execute(engine, statement)


async def test_the_database_rejects_a_bad_request_status(
    settings: Settings, engine: AsyncEngine
) -> None:
    ledger = SqlUsageLedger(engine)
    request = request_for(await new_key(settings, engine))
    await ledger.create_request(request)
    with pytest.raises(IntegrityError):
        await ledger.finish_request(request.id, "done")


async def test_foreign_keys_and_attempt_numbers_are_enforced(
    settings: Settings, engine: AsyncEngine
) -> None:
    ledger, request, attempt = await reserved(settings, engine)
    stranger = RequestRecord(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "req-1", False)
    with pytest.raises(IntegrityError):
        await ledger.create_request(stranger)
    with pytest.raises(IntegrityError):
        await ledger.reserve_attempt(attempt_for(stranger))
    with pytest.raises(IntegrityError):
        await ledger.reserve_attempt(attempt_for(request))  # number 1 again
    # A team with usage history cannot be deleted.
    with pytest.raises(IntegrityError):
        await execute(engine, teams.delete().where(teams.c.id == attempt.team_id))


async def test_the_usage_indexes_exist(engine: AsyncEngine) -> None:
    query = sa.text(
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE tablename IN ('usage_requests', 'usage_attempts')"
    )
    async with engine.connect() as connection:
        indexes = {name: definition for name, definition in await connection.execute(query)}
    assert "(team_id, created_at)" in indexes["ix_usage_requests_team_created"]
    assert "(team_id, budget_month)" in indexes["ix_usage_attempts_team_month"]
    assert "(request_id, attempt_number)" in indexes["uq_usage_attempts_number"]


def test_migration_0004_downgrades_and_upgrades(settings: Settings) -> None:
    config = Config(str(ALEMBIC_INI))

    async def tables_exist() -> list[bool]:
        engine = create_engine(settings)
        try:
            async with engine.connect() as connection:
                return [
                    await connection.scalar(sa.select(sa.func.to_regclass(table.name))) is not None
                    for table in (usage_requests, usage_attempts)
                ]
        finally:
            await engine.dispose()

    try:
        command.downgrade(config, "0003")
        assert asyncio.run(tables_exist()) == [False, False]
    finally:
        command.upgrade(config, "head")
    assert asyncio.run(tables_exist()) == [True, True]


async def test_budget_reservations_are_concurrent_safe_and_expire(
    settings: Settings, engine: AsyncEngine
) -> None:
    _, team = new_team(settings, "budget-test")
    from dataclasses import replace

    store = SqlTeamStore(engine)
    await store.create_team(replace(team, budget_inr=1.0, token_budget=500))
    key = await store.find_key(team.key_prefix)
    assert key is not None

    ledger = SqlUsageLedger(engine)
    month = date(2026, 12, 1)
    r1 = RequestRecord(uuid.uuid4(), key.team_id, key.key_id, "r1", False)
    r2 = RequestRecord(uuid.uuid4(), key.team_id, key.key_id, "r2", False)
    await ledger.create_request(r1)
    await ledger.create_request(r2)

    future = datetime.now(UTC) + timedelta(minutes=5)
    res1, res2 = await asyncio.gather(
        ledger.reserve_budget(r1.id, key.team_id, month, Decimal("0.8"), 100, future),
        ledger.reserve_budget(r2.id, key.team_id, month, Decimal("0.8"), 100, future),
    )
    assert sorted([res1.allowed, res2.allowed]) == [False, True]

    winner = r1.id if res1.allowed else r2.id
    await ledger.settle_budget(winner, "released")
    r3 = RequestRecord(uuid.uuid4(), key.team_id, key.key_id, "r3", False)
    await ledger.create_request(r3)
    res3 = await ledger.reserve_budget(
        r3.id, key.team_id, month, Decimal("0.8"), 100, datetime.now(UTC) - timedelta(seconds=1)
    )
    assert res3.allowed
    assert await ledger.reap_expired_reservations() >= 1


async def test_schema_repair_sequential_attempts_succeed_under_postgres_unique_constraint(
    settings: Settings, engine: AsyncEngine
) -> None:
    from gateway.usage import RequestRecorder

    key = await new_key(settings, engine)
    ledger = SqlUsageLedger(engine)
    recorder = RequestRecorder(ledger, settings, key, "repair-pg-1", False)
    await recorder.start()

    a1 = await recorder.begin("openai", "m-openai", 1)
    await a1.succeeded(finalize_request=False)
    # Second begin() with raw number=1 must auto-increment to attempt_number=2.
    a2 = await recorder.begin("openai", "m-openai", 1)
    await a2.succeeded(finalize_request=False)
    await recorder.finish("succeeded")

    stored_req = await row(engine, usage_requests, recorder.request_id)
    assert stored_req["status"] == "succeeded"
