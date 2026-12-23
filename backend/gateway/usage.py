"""The usage ledger: one record per client request and one per provider attempt.

An attempt is "reserved" when it is recorded and "dispatched" just before the provider is
called, so after a crash a reserved attempt is known never to have been sent. A process that
dies between that write and the call leaves a dispatched attempt that was not sent.

Only attempts hold tokens and money, so a request is never counted twice.
"""

import asyncio
import json
import math
import uuid
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_UP, Decimal
from typing import Annotated, Any, Protocol, TypeVar

import anyio
import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.auth import authenticate, query_database
from gateway.config import Settings
from gateway.db import KeyRecord, metadata, teams
from gateway.errors import ApiError
from gateway.resilience import Failure, FailureKind

T = TypeVar("T")

IST = timezone(timedelta(hours=5, minutes=30))
_COST_STEP = Decimal("0.0000000001")
_PER_MTOK = Decimal(1_000_000)
# A larger count is not believable, and could overflow the cost column.
_MAX_TOKENS = 1_000_000_000
# Extra wait, after the write's own timeout, for a cancelled request to let it finish.
_CANCEL_GRACE_SECONDS = 1.0
_OPEN = ("reserved", "dispatched")
# Assumption: a provider that answers like this before any output does not bill the call.
_NOT_BILLED = frozenset(
    {
        FailureKind.CLIENT_ERROR,
        FailureKind.PROVIDER_AUTH,
        FailureKind.RATE_LIMITED,
        FailureKind.MODEL_NOT_FOUND,
        FailureKind.ENDPOINT_NOT_FOUND,
    }
)

usage_requests = sa.Table(
    "usage_requests",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("team_id", sa.ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("api_key_id", sa.ForeignKey("api_keys.id", ondelete="RESTRICT"), nullable=False),
    # Supplied by the client, so not unique.
    sa.Column("client_request_id", sa.String(128), nullable=False),
    sa.Column("stream", sa.Boolean, nullable=False),
    sa.Column("status", sa.String(16), nullable=False, server_default="in_progress"),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("completed_at", sa.DateTime(timezone=True)),
    sa.Column("requested_model", sa.String(200)),
    sa.Column("provider", sa.String(40)),
    sa.Column("model", sa.String(200)),
    sa.Column("latency_ms", sa.Float),
    sa.Column("ttft_ms", sa.Float),
    sa.Column("cache_hit", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("cache_type", sa.String(16)),
    sa.Column("fallback_used", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("guardrail_action", sa.String(32)),
    sa.Column("error_code", sa.String(64)),
    sa.Column("prompt_id", sa.Uuid),
    sa.Column("prompt_version", sa.Integer),
    sa.Column("input_tokens", sa.BigInteger),
    sa.Column("output_tokens", sa.BigInteger),
    sa.Column("total_tokens", sa.BigInteger),
    sa.Column("cost_inr", sa.Numeric(20, 10)),
)

usage_attempts = sa.Table(
    "usage_attempts",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column(
        "request_id", sa.ForeignKey("usage_requests.id", ondelete="RESTRICT"), nullable=False
    ),
    sa.Column("team_id", sa.ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("attempt_number", sa.Integer, nullable=False),
    sa.Column("provider", sa.String(40), nullable=False),
    sa.Column("model", sa.String(200), nullable=False),
    sa.Column("reported_model", sa.String(200)),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("error_kind", sa.String(32)),
    sa.Column("input_tokens", sa.BigInteger),
    sa.Column("output_tokens", sa.BigInteger),
    sa.Column("total_tokens", sa.BigInteger),
    # The prices at the time of the call. A later price change does not touch them.
    sa.Column("input_inr_per_mtok", sa.Numeric(18, 8)),
    sa.Column("output_inr_per_mtok", sa.Numeric(18, 8)),
    sa.Column("cost_inr", sa.Numeric(20, 10)),
    sa.Column("cost_basis", sa.String(16), nullable=False),
    sa.Column("budget_month", sa.Date, nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("dispatched_at", sa.DateTime(timezone=True)),
    sa.Column("completed_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("request_id", "attempt_number", name="uq_usage_attempts_number"),
)

budget_reservations = sa.Table(
    "budget_reservations",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column(
        "request_id",
        sa.Uuid,
        sa.ForeignKey("usage_requests.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    ),
    sa.Column(
        "team_id",
        sa.Uuid,
        sa.ForeignKey("teams.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("budget_month", sa.Date, nullable=False),
    sa.Column("reserved_inr", sa.Numeric(20, 10), nullable=False),
    sa.Column("reserved_tokens", sa.BigInteger, nullable=False),
    sa.Column("status", sa.String(16), nullable=False, server_default="active"),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("settled_at", sa.DateTime(timezone=True)),
)

budget_events = sa.Table(
    "budget_events",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column(
        "team_id",
        sa.Uuid,
        sa.ForeignKey("teams.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("event_type", sa.String(32), nullable=False),
    sa.Column("budget_month", sa.Date, nullable=False),
    sa.Column("amount_inr", sa.Numeric(20, 10), nullable=False, server_default="0"),
    sa.Column("tokens", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("detail", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)


def budget_month(moment: datetime) -> date:
    """The first day of the calendar month in India for a timezone-aware moment."""
    return moment.astimezone(IST).date().replace(day=1)


def estimate_input_tokens(params: dict[str, Any]) -> int:
    """Conservative input token estimate (~3 chars/token plus per-message framing)."""
    messages = params.get("messages", [])
    chars = 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            chars += len(json.dumps(content, separators=(",", ":")))
        if message.get("tool_calls"):
            chars += len(json.dumps(message["tool_calls"], separators=(",", ":")))
    if params.get("tools"):
        chars += len(json.dumps(params["tools"], separators=(",", ":")))
    return min(_MAX_TOKENS, max(1, math.ceil(chars / 3) + 64 * max(1, len(messages))))


def max_candidate_cost_inr(
    settings: Settings,
    candidates: Sequence[tuple[Any, str]],
    input_tokens: int,
    output_tokens: int,
) -> Decimal:
    """Highest conservative cost across candidate models, using unknown-pricing fallback."""
    highest = Decimal(0)
    for provider, model in candidates:
        name = provider.name if hasattr(provider, "name") else str(provider)
        price = price_for(settings, name, model, allow_fallback=True)
        if price is not None:
            highest = max(highest, price.cost(input_tokens, output_tokens))
    return highest


@dataclass(frozen=True)
class Price:
    input_inr_per_mtok: Decimal
    output_inr_per_mtok: Decimal

    def cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        total = self.input_inr_per_mtok * input_tokens + self.output_inr_per_mtok * output_tokens
        return (total / _PER_MTOK).quantize(_COST_STEP, rounding=ROUND_UP)


def price_for(
    settings: Settings, provider: str, model: str, *, allow_fallback: bool = False
) -> Price | None:
    entry = settings.route_catalog.get(provider, {}).get(model)
    if (
        entry is not None
        and entry.input_inr_per_mtok is not None
        and entry.output_inr_per_mtok is not None
    ):
        return Price(entry.input_inr_per_mtok, entry.output_inr_per_mtok)
    if allow_fallback and settings.unpriced_model_policy == "estimate":
        return Price(
            settings.unpriced_fallback_input_inr_per_mtok,
            settings.unpriced_fallback_output_inr_per_mtok,
        )
    return None


@dataclass(frozen=True)
class Tokens:
    input: int
    output: int
    total: int


def _count(usage: object, name: str) -> int | None:
    value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
    return value if isinstance(value, int) and 0 <= value <= _MAX_TOKENS else None


def read_usage(response: object) -> Tokens | None:
    """Token counts from a completion or a chunk, or None if it carries no complete counts."""
    usage = getattr(response, "usage", None)
    if usage is None:
        extra = getattr(response, "x_groq", None)
        usage = extra.get("usage") if isinstance(extra, dict) else None
    if usage is None:
        return None
    prompt = _count(usage, "prompt_tokens")
    output = _count(usage, "completion_tokens")
    if prompt is None or output is None:
        return None
    total = _count(usage, "total_tokens")
    return Tokens(prompt, output, prompt + output if total is None else total)


@dataclass(frozen=True)
class RequestRecord:
    id: uuid.UUID
    team_id: uuid.UUID
    api_key_id: uuid.UUID
    client_request_id: str
    stream: bool
    requested_model: str | None = None
    provider: str | None = None
    model: str | None = None
    cache_hit: bool = False
    cache_type: str | None = None
    guardrail_action: str | None = None
    prompt_id: uuid.UUID | None = None
    prompt_version: int | None = None


@dataclass(frozen=True)
class AttemptRecord:
    id: uuid.UUID
    request_id: uuid.UUID
    team_id: uuid.UUID
    attempt_number: int
    provider: str
    model: str
    price: Price | None
    budget_month: date


@dataclass(frozen=True)
class Outcome:
    status: str
    cost_basis: str
    tokens: Tokens | None = None
    cost_inr: Decimal | None = None
    error_kind: str | None = None
    reported_model: str | None = None


@dataclass(frozen=True)
class BudgetReservationResult:
    allowed: bool
    reason: str | None = None
    spent_inr: Decimal = Decimal(0)
    reserved_inr: Decimal = Decimal(0)
    budget_inr: Decimal | None = None
    spent_tokens: int = 0
    reserved_tokens: int = 0
    token_budget: int | None = None


@dataclass(frozen=True)
class ProviderModelUsage:
    provider: str
    model: str
    requests: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cost_inr: Decimal


@dataclass(frozen=True)
class UsageSummary:
    team_id: uuid.UUID
    budget_month: date
    currency: str
    total_requests: int
    succeeded_requests: int
    failed_requests: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    actual_cost_inr: Decimal
    estimated_cost_inr: Decimal
    total_cost_inr: Decimal
    reserved_inr: Decimal
    reserved_tokens: int
    budget_inr: Decimal | None
    remaining_budget_inr: Decimal | None
    token_budget: int | None
    remaining_tokens: int | None
    breakdown: list[ProviderModelUsage]


class UsageLedger(Protocol):
    async def create_request(self, record: RequestRecord) -> None: ...
    async def reserve_attempt(self, attempt: AttemptRecord) -> None: ...
    async def mark_dispatched(self, attempt_id: uuid.UUID) -> bool: ...
    async def finish_attempt(self, attempt_id: uuid.UUID, outcome: Outcome) -> bool: ...
    async def finish_request(
        self, request_id: uuid.UUID, status: str, trace: dict[str, Any] | None = None
    ) -> None: ...
    async def reserve_budget(
        self,
        request_id: uuid.UUID,
        team_id: uuid.UUID,
        month: date,
        reserved_inr: Decimal,
        reserved_tokens: int,
        expires_at: datetime,
    ) -> BudgetReservationResult: ...
    async def settle_budget(self, request_id: uuid.UUID, status: str = "settled") -> None: ...
    async def team_usage_summary(self, team_id: uuid.UUID, month: date) -> UsageSummary: ...


class SqlUsageLedger:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def create_request(self, record: RequestRecord) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(
                usage_requests.insert().values(
                    id=record.id,
                    team_id=record.team_id,
                    api_key_id=record.api_key_id,
                    client_request_id=record.client_request_id,
                    stream=record.stream,
                    requested_model=record.requested_model,
                    provider=record.provider,
                    model=record.model,
                    cache_hit=record.cache_hit,
                    cache_type=record.cache_type,
                    guardrail_action=record.guardrail_action,
                    prompt_id=record.prompt_id,
                    prompt_version=record.prompt_version,
                )
            )

    async def reserve_attempt(self, attempt: AttemptRecord) -> None:
        price = attempt.price
        async with self.engine.begin() as connection:
            await connection.execute(
                usage_attempts.insert().values(
                    id=attempt.id,
                    request_id=attempt.request_id,
                    team_id=attempt.team_id,
                    attempt_number=attempt.attempt_number,
                    provider=attempt.provider,
                    model=attempt.model,
                    status="reserved",
                    input_inr_per_mtok=price.input_inr_per_mtok if price else None,
                    output_inr_per_mtok=price.output_inr_per_mtok if price else None,
                    cost_basis="unknown",
                    budget_month=attempt.budget_month,
                )
            )

    async def mark_dispatched(self, attempt_id: uuid.UUID) -> bool:
        statement = (
            usage_attempts.update()
            .where(usage_attempts.c.id == attempt_id, usage_attempts.c.status == "reserved")
            .values(status="dispatched", dispatched_at=sa.func.now())
        )
        async with self.engine.begin() as connection:
            return (await connection.execute(statement)).rowcount == 1

    async def finish_attempt(self, attempt_id: uuid.UUID, outcome: Outcome) -> bool:
        """Settles an open attempt once. A second call changes nothing."""
        tokens = outcome.tokens
        statement = (
            usage_attempts.update()
            .where(usage_attempts.c.id == attempt_id, usage_attempts.c.status.in_(_OPEN))
            .values(
                status=outcome.status,
                error_kind=outcome.error_kind,
                reported_model=outcome.reported_model,
                input_tokens=tokens.input if tokens else None,
                output_tokens=tokens.output if tokens else None,
                total_tokens=tokens.total if tokens else None,
                cost_inr=outcome.cost_inr,
                cost_basis=outcome.cost_basis,
                completed_at=sa.func.now(),
            )
        )
        async with self.engine.begin() as connection:
            return (await connection.execute(statement)).rowcount == 1

    async def finish_request(
        self, request_id: uuid.UUID, status: str, trace: dict[str, Any] | None = None
    ) -> None:
        values: dict[str, Any] = {"status": status, "completed_at": sa.func.now()}
        if trace:
            for key in (
                "provider",
                "model",
                "latency_ms",
                "ttft_ms",
                "cache_hit",
                "cache_type",
                "fallback_used",
                "guardrail_action",
                "error_code",
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "cost_inr",
            ):
                if key in trace and trace[key] is not None:
                    values[key] = trace[key]
        statement = (
            usage_requests.update()
            .where(usage_requests.c.id == request_id, usage_requests.c.status == "in_progress")
            .values(**values)
        )
        async with self.engine.begin() as connection:
            await connection.execute(statement)

    async def reserve_budget(
        self,
        request_id: uuid.UUID,
        team_id: uuid.UUID,
        month: date,
        reserved_inr: Decimal,
        reserved_tokens: int,
        expires_at: datetime,
    ) -> BudgetReservationResult:
        now = datetime.now(UTC)
        async with self.engine.begin() as connection:
            team_row = (
                (
                    await connection.execute(
                        sa.select(teams.c.budget_inr, teams.c.token_budget)
                        .where(teams.c.id == team_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .one_or_none()
            )
            if team_row is None:
                return BudgetReservationResult(allowed=False, reason="team_not_found")
            budget_inr: Decimal | None = team_row["budget_inr"]
            token_budget: int | None = team_row["token_budget"]

            expired_rows = (
                await connection.execute(
                    budget_reservations.update()
                    .where(
                        budget_reservations.c.team_id == team_id,
                        budget_reservations.c.status == "active",
                        budget_reservations.c.expires_at < now,
                    )
                    .values(status="expired", settled_at=now)
                    .returning(
                        budget_reservations.c.budget_month,
                        budget_reservations.c.reserved_inr,
                        budget_reservations.c.reserved_tokens,
                    )
                )
            ).fetchall()
            for exp in expired_rows:
                await connection.execute(
                    budget_events.insert().values(
                        id=uuid.uuid4(),
                        team_id=team_id,
                        event_type="expired",
                        budget_month=exp.budget_month,
                        amount_inr=exp.reserved_inr,
                        tokens=exp.reserved_tokens,
                    )
                )

            if budget_inr is None and token_budget is None:
                return BudgetReservationResult(allowed=True)

            spent_row = (
                (
                    await connection.execute(
                        sa.select(
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                                "spent_inr"
                            ),
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.total_tokens), 0).label(
                                "spent_tokens"
                            ),
                        ).where(
                            usage_attempts.c.team_id == team_id,
                            usage_attempts.c.budget_month == month,
                        )
                    )
                )
                .mappings()
                .one()
            )
            active_row = (
                (
                    await connection.execute(
                        sa.select(
                            sa.func.coalesce(
                                sa.func.sum(budget_reservations.c.reserved_inr), 0
                            ).label("active_inr"),
                            sa.func.coalesce(
                                sa.func.sum(budget_reservations.c.reserved_tokens), 0
                            ).label("active_tokens"),
                        ).where(
                            budget_reservations.c.team_id == team_id,
                            budget_reservations.c.budget_month == month,
                            budget_reservations.c.status == "active",
                        )
                    )
                )
                .mappings()
                .one()
            )
            spent_inr = Decimal(spent_row["spent_inr"])
            spent_tokens = int(spent_row["spent_tokens"])
            active_inr = Decimal(active_row["active_inr"])
            active_tokens = int(active_row["active_tokens"])

            inr_exceeded = budget_inr is not None and (
                budget_inr <= 0
                or spent_inr + active_inr >= budget_inr
                or spent_inr + active_inr + reserved_inr > budget_inr
            )
            tokens_exceeded = token_budget is not None and (
                token_budget <= 0
                or spent_tokens + active_tokens >= token_budget
                or spent_tokens + active_tokens + reserved_tokens > token_budget
            )
            if inr_exceeded or tokens_exceeded:
                reason = "inr_budget_exceeded" if inr_exceeded else "token_budget_exceeded"
                await connection.execute(
                    budget_events.insert().values(
                        id=uuid.uuid4(),
                        team_id=team_id,
                        event_type="exceeded",
                        budget_month=month,
                        amount_inr=reserved_inr,
                        tokens=reserved_tokens,
                        detail={"reason": reason},
                    )
                )
                return BudgetReservationResult(
                    allowed=False,
                    reason=reason,
                    spent_inr=spent_inr,
                    reserved_inr=active_inr,
                    budget_inr=budget_inr,
                    spent_tokens=spent_tokens,
                    reserved_tokens=active_tokens,
                    token_budget=token_budget,
                )

            await connection.execute(
                budget_reservations.insert().values(
                    id=uuid.uuid4(),
                    request_id=request_id,
                    team_id=team_id,
                    budget_month=month,
                    reserved_inr=reserved_inr,
                    reserved_tokens=reserved_tokens,
                    status="active",
                    expires_at=expires_at,
                )
            )
            return BudgetReservationResult(
                allowed=True,
                spent_inr=spent_inr,
                reserved_inr=active_inr + reserved_inr,
                budget_inr=budget_inr,
                spent_tokens=spent_tokens,
                reserved_tokens=active_tokens + reserved_tokens,
                token_budget=token_budget,
            )

    async def settle_budget(self, request_id: uuid.UUID, status: str = "settled") -> None:
        now = datetime.now(UTC)
        statement = (
            budget_reservations.update()
            .where(
                budget_reservations.c.request_id == request_id,
                budget_reservations.c.status == "active",
            )
            .values(status=status, settled_at=now)
        )
        async with self.engine.begin() as connection:
            await connection.execute(statement)

    async def reap_expired_reservations(self) -> int:
        """Atomically reaps expired active reservations and recovers abandoned requests.

        Uses UPDATE ... RETURNING so concurrent application instances never process the same
        expired reservation twice.
        """
        now = datetime.now(UTC)
        statement = (
            budget_reservations.update()
            .where(
                budget_reservations.c.status == "active",
                budget_reservations.c.expires_at < now,
            )
            .values(status="expired", settled_at=now)
            .returning(
                budget_reservations.c.request_id,
                budget_reservations.c.team_id,
                budget_reservations.c.budget_month,
                budget_reservations.c.reserved_inr,
                budget_reservations.c.reserved_tokens,
            )
        )
        async with self.engine.begin() as connection:
            expired_rows = (await connection.execute(statement)).fetchall()
            if not expired_rows:
                return 0
            req_ids = [r.request_id for r in expired_rows]
            await connection.execute(
                budget_events.insert(),
                [
                    {
                        "id": uuid.uuid4(),
                        "team_id": r.team_id,
                        "event_type": "expired",
                        "budget_month": r.budget_month,
                        "amount_inr": r.reserved_inr,
                        "tokens": r.reserved_tokens,
                    }
                    for r in expired_rows
                ],
            )
            await connection.execute(
                usage_requests.update()
                .where(
                    usage_requests.c.id.in_(req_ids),
                    usage_requests.c.status == "in_progress",
                )
                .values(status="interrupted", completed_at=now)
            )
            await connection.execute(
                usage_attempts.update()
                .where(
                    usage_attempts.c.request_id.in_(req_ids),
                    usage_attempts.c.status.in_(_OPEN),
                )
                .values(status="interrupted", cost_basis="unknown", completed_at=now)
            )
            return len(expired_rows)

    async def team_usage_summary(self, team_id: uuid.UUID, month: date) -> UsageSummary:
        month_start = datetime(month.year, month.month, 1, tzinfo=IST).astimezone(UTC)
        if month.month == 12:
            next_month = datetime(month.year + 1, 1, 1, tzinfo=IST).astimezone(UTC)
        else:
            next_month = datetime(month.year, month.month + 1, 1, tzinfo=IST).astimezone(UTC)

        async with self.engine.connect() as connection:
            team_row = (
                (
                    await connection.execute(
                        sa.select(teams.c.budget_inr, teams.c.token_budget).where(
                            teams.c.id == team_id
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            req_row = (
                (
                    await connection.execute(
                        sa.select(
                            sa.func.count().label("total_requests"),
                            sa.func.count()
                            .filter(usage_requests.c.status == "succeeded")
                            .label("succeeded_requests"),
                            sa.func.count()
                            .filter(usage_requests.c.status == "failed")
                            .label("failed_requests"),
                        ).where(
                            usage_requests.c.team_id == team_id,
                            usage_requests.c.created_at >= month_start,
                            usage_requests.c.created_at < next_month,
                        )
                    )
                )
                .mappings()
                .one()
            )
            att_row = (
                (
                    await connection.execute(
                        sa.select(
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.input_tokens), 0).label(
                                "input_tokens"
                            ),
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.output_tokens), 0).label(
                                "output_tokens"
                            ),
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.total_tokens), 0).label(
                                "total_tokens"
                            ),
                            sa.func.coalesce(
                                sa.func.sum(usage_attempts.c.cost_inr).filter(
                                    usage_attempts.c.cost_basis == "provider_usage"
                                ),
                                0,
                            ).label("actual_cost_inr"),
                            sa.func.coalesce(
                                sa.func.sum(usage_attempts.c.cost_inr).filter(
                                    usage_attempts.c.cost_basis == "estimated"
                                ),
                                0,
                            ).label("estimated_cost_inr"),
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                                "total_cost_inr"
                            ),
                        ).where(
                            usage_attempts.c.team_id == team_id,
                            usage_attempts.c.budget_month == month,
                        )
                    )
                )
                .mappings()
                .one()
            )
            res_row = (
                (
                    await connection.execute(
                        sa.select(
                            sa.func.coalesce(
                                sa.func.sum(budget_reservations.c.reserved_inr), 0
                            ).label("reserved_inr"),
                            sa.func.coalesce(
                                sa.func.sum(budget_reservations.c.reserved_tokens), 0
                            ).label("reserved_tokens"),
                        ).where(
                            budget_reservations.c.team_id == team_id,
                            budget_reservations.c.budget_month == month,
                            budget_reservations.c.status == "active",
                        )
                    )
                )
                .mappings()
                .one()
            )
            breakdown_rows = (
                (
                    await connection.execute(
                        sa.select(
                            usage_attempts.c.provider,
                            usage_attempts.c.model,
                            sa.func.count().label("requests"),
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.input_tokens), 0).label(
                                "input_tokens"
                            ),
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.output_tokens), 0).label(
                                "output_tokens"
                            ),
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.total_tokens), 0).label(
                                "total_tokens"
                            ),
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                                "cost_inr"
                            ),
                        )
                        .where(
                            usage_attempts.c.team_id == team_id,
                            usage_attempts.c.budget_month == month,
                        )
                        .group_by(usage_attempts.c.provider, usage_attempts.c.model)
                        .order_by(sa.desc("cost_inr"), usage_attempts.c.provider)
                    )
                )
                .mappings()
                .all()
            )

        budget_inr = team_row["budget_inr"] if team_row else None
        token_budget = team_row["token_budget"] if team_row else None
        total_cost = Decimal(att_row["total_cost_inr"])
        reserved_inr = Decimal(res_row["reserved_inr"])
        total_tokens = int(att_row["total_tokens"])
        reserved_tokens = int(res_row["reserved_tokens"])
        remaining_inr = (
            max(Decimal(0), budget_inr - total_cost - reserved_inr)
            if budget_inr is not None
            else None
        )
        remaining_tokens = (
            max(0, token_budget - total_tokens - reserved_tokens)
            if token_budget is not None
            else None
        )
        return UsageSummary(
            team_id=team_id,
            budget_month=month,
            currency="INR",
            total_requests=int(req_row["total_requests"]),
            succeeded_requests=int(req_row["succeeded_requests"]),
            failed_requests=int(req_row["failed_requests"]),
            input_tokens=int(att_row["input_tokens"]),
            output_tokens=int(att_row["output_tokens"]),
            total_tokens=total_tokens,
            actual_cost_inr=Decimal(att_row["actual_cost_inr"]),
            estimated_cost_inr=Decimal(att_row["estimated_cost_inr"]),
            total_cost_inr=total_cost,
            reserved_inr=reserved_inr,
            reserved_tokens=reserved_tokens,
            budget_inr=budget_inr,
            remaining_budget_inr=remaining_inr,
            token_budget=token_budget,
            remaining_tokens=remaining_tokens,
            breakdown=[
                ProviderModelUsage(
                    provider=r["provider"],
                    model=r["model"],
                    requests=int(r["requests"]),
                    input_tokens=int(r["input_tokens"]),
                    output_tokens=int(r["output_tokens"]),
                    total_tokens=int(r["total_tokens"]),
                    cost_inr=Decimal(r["cost_inr"]),
                )
                for r in breakdown_rows
            ],
        )


class ReservationReaper:
    """Periodic background worker that recovers expired budget reservations and stuck requests."""

    def __init__(self, ledger: SqlUsageLedger, interval_seconds: float = 30.0) -> None:
        self._ledger = ledger
        self._interval = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self.total_reaped = 0
        self.error_count = 0

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def reap_once(self) -> int:
        try:
            count = await self._ledger.reap_expired_reservations()
            self.total_reaped += count
            if count > 0:
                structlog.get_logger("gateway.usage").info("reservations_reaped", count=count)
            return count
        except Exception as error:
            self.error_count += 1
            structlog.get_logger("gateway.usage").warning(
                "reservation_reap_failed", error_type=type(error).__name__
            )
            return 0

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            await self.reap_once()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


class RequestRecorder:
    """Writes the ledger for one request. It is the executor's attempt log."""

    def __init__(
        self,
        ledger: UsageLedger,
        settings: Settings,
        key: KeyRecord,
        client_request_id: str,
        stream: bool,
        *,
        requested_model: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        guardrail_action: str | None = None,
        prompt_id: uuid.UUID | None = None,
        prompt_version: int | None = None,
    ) -> None:
        self._ledger = ledger
        self._settings = settings
        self._has_inr_budget = key.budget_inr is not None
        self._started = datetime.now(UTC)
        self._trace: dict[str, Any] = {}
        self._attempt_count = 0
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        self._total_tokens = 0
        self._total_cost_inr = Decimal(0)
        self._has_cost = False
        self._has_tokens = False
        self._record = RequestRecord(
            uuid.uuid4(),
            key.team_id,
            key.key_id,
            client_request_id[:128],
            stream,
            requested_model=requested_model,
            provider=provider,
            model=model,
            guardrail_action=guardrail_action,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
        )

    @property
    def request_id(self) -> uuid.UUID:
        return self._record.id

    @property
    def final_provider(self) -> str:
        return str(self._trace.get("provider") or self._record.provider or "")

    @property
    def final_model(self) -> str:
        return str(self._trace.get("model") or self._record.model or "")

    @property
    def total_tokens(self) -> int:
        return self._total_tokens

    @property
    def total_cost_inr(self) -> Decimal:
        return self._total_cost_inr

    def set_trace(self, **kwargs: Any) -> None:
        self._trace.update(kwargs)

    def add_attempt_totals(self, tokens: Tokens | None, cost_inr: Decimal | None) -> None:
        if tokens is not None:
            self._has_tokens = True
            self._total_input_tokens += tokens.input
            self._total_output_tokens += tokens.output
            self._total_tokens += tokens.total
            self._trace["input_tokens"] = self._total_input_tokens
            self._trace["output_tokens"] = self._total_output_tokens
            self._trace["total_tokens"] = self._total_tokens
        if cost_inr is not None:
            self._has_cost = True
            self._total_cost_inr += cost_inr
            self._trace["cost_inr"] = self._total_cost_inr

    async def start(self) -> None:
        await self._require(self._ledger.create_request(self._record))

    async def reserve_budget(self, reserved_inr: Decimal, reserved_tokens: int) -> None:
        now = datetime.now(UTC)
        month = budget_month(now)
        expires_at = now + timedelta(seconds=self._settings.budget_reservation_ttl_seconds)
        result = await self._require(
            self._ledger.reserve_budget(
                self._record.id,
                self._record.team_id,
                month,
                reserved_inr,
                reserved_tokens,
                expires_at,
            )
        )
        if not result.allowed:
            raise ApiError(
                429,
                "budget_exceeded",
                "Monthly team budget exceeded."
                if result.reason != "token_budget_exceeded"
                else "Monthly team token budget exceeded.",
            )

    async def begin(self, provider: str, model: str, number: int) -> "AttemptRecorder":
        """Records an attempt before the provider is called. If that fails, no call is made."""
        del number  # monotonic per-request numbering prevents collisions across repair retries
        self._attempt_count += 1
        attempt_number = self._attempt_count
        self._trace["provider"] = provider
        self._trace["model"] = model
        self._trace["fallback_used"] = attempt_number > 1
        catalog_price = price_for(self._settings, provider, model)
        fallback_price = (
            price_for(self._settings, provider, model, allow_fallback=True)
            if catalog_price is None and self._has_inr_budget
            else None
        )
        attempt_price = catalog_price if catalog_price is not None else fallback_price
        is_estimated_price = catalog_price is None and fallback_price is not None
        attempt = AttemptRecord(
            id=uuid.uuid4(),
            request_id=self._record.id,
            team_id=self._record.team_id,
            attempt_number=attempt_number,
            provider=provider,
            model=model,
            price=attempt_price,
            budget_month=budget_month(datetime.now(UTC)),
        )
        recorder = AttemptRecorder(self, attempt, estimated_price=is_estimated_price)
        try:
            await self._require(self._ledger.reserve_attempt(attempt))
            if not await self._require(self._ledger.mark_dispatched(attempt.id)):
                raise ApiError(503, "usage_store_unavailable", "The service is unavailable.")
        except ApiError:
            await recorder.not_sent()
            raise
        except BaseException:
            await recorder.not_sent()
            raise
        return recorder

    async def finish(self, status: str, trace: dict[str, Any] | None = None) -> None:
        merged = dict(self._trace)
        if trace:
            merged.update(trace)
        if "latency_ms" not in merged:
            merged["latency_ms"] = round(
                (datetime.now(UTC) - self._started).total_seconds() * 1000, 2
            )
        await self.best_effort(self._finish_and_settle(status, merged))

    async def _finish_and_settle(self, status: str, trace: dict[str, Any]) -> None:
        await self._ledger.finish_request(self._record.id, status, trace)
        await self._ledger.settle_budget(
            self._record.id, "released" if status == "failed" else "settled"
        )

    async def settle(self, attempt_id: uuid.UUID, outcome: Outcome) -> None:
        await self.best_effort(self._ledger.finish_attempt(attempt_id, outcome))

    async def _require(self, operation: Awaitable[T]) -> T:
        try:
            async with asyncio.timeout(self._settings.dependency_timeout_seconds):
                return await operation
        except Exception as error:
            structlog.get_logger("gateway.usage").warning(
                "usage_store_unavailable", error_type=type(error).__name__
            )
            raise ApiError(503, "usage_store_unavailable", "The service is unavailable.") from None

    async def best_effort(self, operation: Awaitable[object]) -> None:
        """For writes after a provider call: neither a failure nor a cancellation loses them.

        The write runs in its own task, so cancelling the caller does not cancel it. The
        caller waits for it, for a limited time, and is then cancelled as it would have been.
        """
        seconds = self._settings.dependency_timeout_seconds
        write = asyncio.create_task(self._write(operation, seconds))
        loop = asyncio.get_running_loop()
        give_up_at = loop.time() + seconds + _CANCEL_GRACE_SECONDS
        cancelled: asyncio.CancelledError | None = None
        # The shield stops an AnyIO scope from cancelling again and again. It does not stop
        # asyncio's task.cancel(), which the loop handles.
        with anyio.CancelScope(shield=True):
            while not write.done() and (left := give_up_at - loop.time()) > 0:
                try:
                    await asyncio.wait({write}, timeout=left)
                except asyncio.CancelledError as error:
                    cancelled = error
        if not write.done():
            write.cancel()
            structlog.get_logger("gateway.usage").warning(
                "usage_not_recorded", error_type="TimeoutError"
            )
        if cancelled is not None:
            raise cancelled

    async def _write(self, operation: Awaitable[object], seconds: float) -> None:
        try:
            async with asyncio.timeout(seconds):
                await operation
        except Exception as error:
            structlog.get_logger("gateway.usage").warning(
                "usage_not_recorded", error_type=type(error).__name__
            )


class AttemptRecorder:
    """One provider attempt. Only the first of the finishing calls has an effect."""

    def __init__(
        self, request: RequestRecorder, attempt: AttemptRecord, *, estimated_price: bool = False
    ) -> None:
        self._request = request
        self._attempt = attempt
        self._estimated_price = estimated_price
        self._tokens: Tokens | None = None
        self._reported_model: str | None = None
        self._done = False

    def observe(self, response: object) -> None:
        self._tokens = read_usage(response) or self._tokens
        model = getattr(response, "model", None)
        if isinstance(model, str):
            self._reported_model = model[:200]

    async def succeeded(self, *, finalize_request: bool = True) -> None:
        if await self._finish("succeeded") and finalize_request:
            await self._request.finish("succeeded")

    async def failed(self, failure: Failure, *, output_started: bool = False) -> None:
        rejected = not output_started and failure.kind in _NOT_BILLED
        finished = await self._finish("rejected" if rejected else "failed", failure.kind.value)
        # Before any output, a retry or another provider may still answer.
        if finished and output_started:
            await self._request.finish("failed")

    async def interrupted(self) -> None:
        if await self._finish("interrupted"):
            await self._request.finish("interrupted")

    async def not_sent(self) -> None:
        await self._finish("released")

    async def _finish(self, status: str, error_kind: str | None = None) -> bool:
        if self._done:
            return False
        self._done = True
        tokens, price = self._tokens, self._attempt.price
        cost: Decimal | None = None
        basis = "unknown"
        if status in ("rejected", "released"):
            cost, basis = Decimal(0), "not_billed"
        elif tokens is not None and price is not None:
            cost = price.cost(tokens.input, tokens.output)
            basis = "estimated" if self._estimated_price else "provider_usage"
        outcome = Outcome(status, basis, tokens, cost, error_kind, self._reported_model)
        self._request.add_attempt_totals(tokens, cost)
        if error_kind is not None:
            self._request.set_trace(error_code=error_kind)
        await self._request.settle(self._attempt.id, outcome)
        return True


router = APIRouter(tags=["usage"])


class ProviderModelUsageResponse(BaseModel):
    provider: str
    model: str
    requests: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cost_inr: str


class UsageSummaryResponse(BaseModel):
    team_id: str
    budget_month: str
    currency: str
    total_requests: int
    succeeded_requests: int
    failed_requests: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    actual_cost_inr: str
    estimated_cost_inr: str
    total_cost_inr: str
    reserved_inr: str
    reserved_tokens: int
    budget_inr: str | None
    remaining_budget_inr: str | None
    token_budget: int | None
    remaining_tokens: int | None
    breakdown: list[ProviderModelUsageResponse]


def _parse_month(value: str | None) -> date:
    if value is None:
        return budget_month(datetime.now(UTC))
    try:
        parsed = date.fromisoformat(f"{value}-01") if len(value) == 7 else date.fromisoformat(value)
    except ValueError:
        raise ApiError(400, "invalid_month", "Month must be YYYY-MM or YYYY-MM-DD.") from None
    return parsed.replace(day=1)


@router.get("/v1/usage", response_model=UsageSummaryResponse)
async def get_team_usage(
    request: Request,
    key: Annotated[KeyRecord, Depends(authenticate)],
    month: str | None = Query(default=None, description="Month in YYYY-MM format (IST)"),
) -> UsageSummaryResponse:
    settings: Settings = request.app.state.settings
    target_month = _parse_month(month)
    summary = await query_database(
        settings, request.app.state.ledger.team_usage_summary(key.team_id, target_month)
    )
    return UsageSummaryResponse(
        team_id=str(summary.team_id),
        budget_month=summary.budget_month.isoformat(),
        currency=summary.currency,
        total_requests=summary.total_requests,
        succeeded_requests=summary.succeeded_requests,
        failed_requests=summary.failed_requests,
        input_tokens=summary.input_tokens,
        output_tokens=summary.output_tokens,
        total_tokens=summary.total_tokens,
        actual_cost_inr=str(summary.actual_cost_inr),
        estimated_cost_inr=str(summary.estimated_cost_inr),
        total_cost_inr=str(summary.total_cost_inr),
        reserved_inr=str(summary.reserved_inr),
        reserved_tokens=summary.reserved_tokens,
        budget_inr=str(summary.budget_inr) if summary.budget_inr is not None else None,
        remaining_budget_inr=(
            str(summary.remaining_budget_inr) if summary.remaining_budget_inr is not None else None
        ),
        token_budget=summary.token_budget,
        remaining_tokens=summary.remaining_tokens,
        breakdown=[
            ProviderModelUsageResponse(
                provider=b.provider,
                model=b.model,
                requests=b.requests,
                input_tokens=b.input_tokens,
                output_tokens=b.output_tokens,
                total_tokens=b.total_tokens,
                cost_inr=str(b.cost_inr),
            )
            for b in summary.breakdown
        ],
    )
