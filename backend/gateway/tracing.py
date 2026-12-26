"""M6 Observability and Tracing: dashboard metrics, p50/p95 latency, traces, and async queue."""

import asyncio
import math
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.control_auth import UserRecord, require_user, resolve_team_scope
from gateway.db import teams
from gateway.errors import ApiError
from gateway.guardrails import guardrail_events, redact_value
from gateway.usage import (
    RequestRecord,
    UsageLedger,
    budget_reservations,
    usage_attempts,
    usage_requests,
)

router = APIRouter(prefix="/admin/v1", tags=["observability"])

TraceHandler = Callable[[dict[str, Any]], Awaitable[None]]


class TraceProcessor:
    """Non-blocking background trace event queue processed asynchronously.

    Durability guarantee:
    - Billable provider requests and attempts are persisted synchronously in PostgreSQL via
      RequestRecorder/UsageLedger and never depend on this queue.
    - Cache-hit telemetry and lightweight request trace updates enqueue here so they do not
      block the user-facing response path; stop() drains pending items up to 5 seconds on
      graceful shutdown. If the bounded queue (2048 items) saturates, dropped_count increments
      and a warning is logged without corrupting request accounting.
    """

    def __init__(
        self,
        ledger: UsageLedger | None = None,
        handler: TraceHandler | None = None,
        maxsize: int = 2048,
    ) -> None:
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        self._task: asyncio.Task[None] | None = None
        self._ledger = ledger
        self._handler = handler
        self.processed_count = 0
        self.failed_count = 0
        self.dropped_count = 0

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._drain())

    def enqueue(self, event: dict[str, Any]) -> bool:
        if self._task is None:
            self.start()
        sanitized = dict(event)
        if isinstance(sanitized.get("trace"), dict):
            sanitized["trace"], _ = redact_value(sanitized["trace"])
        try:
            self._queue.put_nowait(sanitized)
            return True
        except asyncio.QueueFull:
            self.dropped_count += 1
            structlog.get_logger("gateway.tracing").warning(
                "trace_queue_full", dropped_count=self.dropped_count
            )
            return False

    async def _process_event(self, event: dict[str, Any]) -> None:
        if self._handler is not None:
            await self._handler(event)
            return
        ledger = self._ledger
        if ledger is None:
            return
        kind = event.get("kind")
        if kind == "cache_hit":
            record: RequestRecord = event["record"]
            await ledger.create_request(record)
            await ledger.finish_request(record.id, "succeeded", event.get("trace"))
        elif kind == "request_trace":
            request_id: uuid.UUID = event["request_id"]
            await ledger.finish_request(request_id, str(event["status"]), event.get("trace"))

    async def _drain(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                await self._process_event(event)
                self.processed_count += 1
                structlog.get_logger("gateway.tracing").debug(
                    "trace_processed", request_id=event.get("request_id")
                )
            except Exception as error:
                self.failed_count += 1
                structlog.get_logger("gateway.tracing").warning(
                    "trace_processing_failed",
                    error_type=type(error).__name__,
                    request_id=event.get("request_id"),
                )
            finally:
                self._queue.task_done()

    async def flush(self, timeout_seconds: float = 5.0) -> None:
        if not self._queue.empty():
            async with asyncio.timeout(timeout_seconds):
                await self._queue.join()

    async def stop(self) -> None:
        if self._task is not None:
            try:
                await self.flush(timeout_seconds=5.0)
            except Exception as error:
                structlog.get_logger("gateway.tracing").warning(
                    "trace_flush_failed",
                    error_type=type(error).__name__,
                    remaining=self._queue.qsize(),
                )
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 2)
    idx = (len(sorted_values) - 1) * (pct / 100.0)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(sorted_values[lo], 2)
    frac = idx - lo
    return round(sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac, 2)


def _engine(request: Request) -> AsyncEngine:
    return request.app.state.engine  # type: ignore[no-any-return]


@router.get("/overview")
async def get_overview(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> dict[str, Any]:
    scoped_team = resolve_team_scope(user, team_id)
    engine = _engine(request)
    since = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    from datetime import timedelta

    since = since - timedelta(days=days - 1)

    req_filters: list[Any] = [usage_requests.c.created_at >= since]
    att_filters: list[Any] = [usage_attempts.c.created_at >= since]
    if scoped_team is not None:
        req_filters.append(usage_requests.c.team_id == scoped_team)
        att_filters.append(usage_attempts.c.team_id == scoped_team)

    async with engine.connect() as conn:
        req_agg = (
            (
                await conn.execute(
                    sa.select(
                        sa.func.count().label("total_requests"),
                        sa.func.count()
                        .filter(usage_requests.c.status == "succeeded")
                        .label("succeeded_requests"),
                        sa.func.count()
                        .filter(usage_requests.c.status.in_(("failed", "interrupted")))
                        .label("failed_requests"),
                        sa.func.count()
                        .filter(usage_requests.c.cache_hit.is_(True))
                        .label("cache_hits"),
                        sa.func.count()
                        .filter(usage_requests.c.fallback_used.is_(True))
                        .label("fallback_count"),
                        sa.func.percentile_cont(0.5)
                        .within_group(usage_requests.c.latency_ms)
                        .filter(usage_requests.c.latency_ms.is_not(None))
                        .label("latency_p50_ms"),
                        sa.func.percentile_cont(0.95)
                        .within_group(usage_requests.c.latency_ms)
                        .filter(usage_requests.c.latency_ms.is_not(None))
                        .label("latency_p95_ms"),
                    ).where(*req_filters)
                )
            )
            .mappings()
            .one()
        )
        req_rows = (
            (
                await conn.execute(
                    sa.select(
                        usage_requests.c.id,
                        usage_requests.c.team_id,
                        usage_requests.c.client_request_id,
                        usage_requests.c.status,
                        usage_requests.c.provider,
                        usage_requests.c.model,
                        usage_requests.c.latency_ms,
                        usage_requests.c.cache_hit,
                        usage_requests.c.cache_type,
                        usage_requests.c.fallback_used,
                        usage_requests.c.guardrail_action,
                        usage_requests.c.total_tokens,
                        usage_requests.c.cost_inr,
                        usage_requests.c.created_at,
                    )
                    .where(*req_filters)
                    .order_by(usage_requests.c.created_at.desc())
                    .limit(15)
                )
            )
            .mappings()
            .all()
        )
        att_agg = (
            (
                await conn.execute(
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
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                            "cost_inr"
                        ),
                    ).where(*att_filters)
                )
            )
            .mappings()
            .one()
        )
        provider_rows = (
            (
                await conn.execute(
                    sa.select(
                        usage_attempts.c.provider,
                        sa.func.count().label("attempts"),
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.total_tokens), 0).label(
                            "tokens"
                        ),
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                            "cost_inr"
                        ),
                    )
                    .where(*att_filters)
                    .group_by(usage_attempts.c.provider)
                )
            )
            .mappings()
            .all()
        )
        team_query = sa.select(
            teams.c.id, teams.c.name, teams.c.slug, teams.c.budget_inr, teams.c.token_budget
        )
        if scoped_team is not None:
            team_query = team_query.where(teams.c.id == scoped_team)
        team_rows = (await conn.execute(team_query)).mappings().all()

        team_spend_rows = (
            (
                await conn.execute(
                    sa.select(
                        usage_attempts.c.team_id,
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                            "cost_inr"
                        ),
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.total_tokens), 0).label(
                            "tokens"
                        ),
                    )
                    .where(*att_filters)
                    .group_by(usage_attempts.c.team_id)
                )
            )
            .mappings()
            .all()
        )
        guardrail_count = int(
            (
                await conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(guardrail_events)
                    .where(
                        guardrail_events.c.created_at >= since,
                        *(
                            [guardrail_events.c.team_id == scoped_team]
                            if scoped_team is not None
                            else []
                        ),
                    )
                )
            )
            or 0
        )
        active_res_inr = Decimal(
            (
                await conn.scalar(
                    sa.select(
                        sa.func.coalesce(sa.func.sum(budget_reservations.c.reserved_inr), 0)
                    ).where(
                        budget_reservations.c.status == "active",
                        *(
                            [budget_reservations.c.team_id == scoped_team]
                            if scoped_team is not None
                            else []
                        ),
                    )
                )
            )
            or 0
        )

    total_requests = int(req_agg["total_requests"])
    succeeded = int(req_agg["succeeded_requests"])
    failed = int(req_agg["failed_requests"])
    cache_hits = int(req_agg["cache_hits"])
    fallbacks = int(req_agg["fallback_count"])
    p50_ms = round(float(req_agg["latency_p50_ms"] or 0.0), 2)
    p95_ms = round(float(req_agg["latency_p95_ms"] or 0.0), 2)

    team_names = {r["id"]: r["name"] for r in team_rows}
    spend_map = {r["team_id"]: r for r in team_spend_rows}
    team_breakdown = [
        {
            "team_id": str(t["id"]),
            "team_name": t["name"],
            "slug": t["slug"],
            "budget_inr": str(t["budget_inr"]) if t["budget_inr"] is not None else None,
            "spend_inr": str(Decimal(spend_map[t["id"]]["cost_inr"]))
            if t["id"] in spend_map
            else "0",
            "tokens": int(spend_map[t["id"]]["tokens"]) if t["id"] in spend_map else 0,
        }
        for t in team_rows
    ]
    total_budget_inr = sum(
        (Decimal(t["budget_inr"]) for t in team_rows if t["budget_inr"] is not None), Decimal(0)
    )
    total_cost_inr = Decimal(att_agg["cost_inr"])

    return {
        "currency": "INR",
        "total_requests": total_requests,
        "succeeded_requests": succeeded,
        "failed_requests": failed,
        "success_rate": round(succeeded / total_requests, 4) if total_requests else 1.0,
        "error_rate": round(failed / total_requests, 4) if total_requests else 0.0,
        "cache_hits": cache_hits,
        "cache_hit_ratio": round(cache_hits / total_requests, 4) if total_requests else 0.0,
        "fallback_count": fallbacks,
        "guardrail_events": guardrail_count,
        "latency_p50_ms": p50_ms,
        "latency_p95_ms": p95_ms,
        "input_tokens": int(att_agg["input_tokens"]),
        "output_tokens": int(att_agg["output_tokens"]),
        "total_tokens": int(att_agg["total_tokens"]),
        "total_cost_inr": str(total_cost_inr),
        "active_reserved_inr": str(active_res_inr),
        "configured_budget_inr": str(total_budget_inr),
        "provider_distribution": [
            {
                "provider": r["provider"],
                "attempts": int(r["attempts"]),
                "tokens": int(r["tokens"]),
                "cost_inr": str(Decimal(r["cost_inr"])),
            }
            for r in provider_rows
        ],
        "team_breakdown": team_breakdown,
        "recent_activity": [
            {
                "id": str(r["id"]),
                "client_request_id": r["client_request_id"],
                "team_id": str(r["team_id"]),
                "team_name": team_names.get(r["team_id"], str(r["team_id"])),
                "status": r["status"],
                "provider": r["provider"],
                "model": r["model"],
                "latency_ms": r["latency_ms"],
                "cache_hit": r["cache_hit"],
                "fallback_used": r["fallback_used"],
                "total_tokens": r["total_tokens"],
                "cost_inr": str(r["cost_inr"]) if r["cost_inr"] is not None else None,
                "created_at": r["created_at"].isoformat(),
            }
            for r in req_rows[:15]
        ],
    }


@router.get("/traces")
async def list_traces(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
    provider: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    cache_hit: Annotated[bool | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    scoped_team = resolve_team_scope(user, team_id)
    filters: list[Any] = []
    if scoped_team is not None:
        filters.append(usage_requests.c.team_id == scoped_team)
    if provider:
        filters.append(usage_requests.c.provider == provider)
    if status:
        filters.append(usage_requests.c.status == status)
    if cache_hit is not None:
        filters.append(usage_requests.c.cache_hit == cache_hit)

    engine = _engine(request)
    async with engine.connect() as conn:
        total = int(
            (
                await conn.scalar(
                    sa.select(sa.func.count()).select_from(usage_requests).where(*filters)
                )
            )
            or 0
        )
        rows = (
            (
                await conn.execute(
                    sa.select(usage_requests, teams.c.name.label("team_name"))
                    .join_from(usage_requests, teams)
                    .where(*filters)
                    .order_by(usage_requests.c.created_at.desc())
                    .limit(limit)
                    .offset(offset)
                )
            )
            .mappings()
            .all()
        )
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [
            {
                "id": str(r["id"]),
                "team_id": str(r["team_id"]),
                "team_name": r["team_name"],
                "client_request_id": r["client_request_id"],
                "stream": r["stream"],
                "status": r["status"],
                "requested_model": r["requested_model"],
                "provider": r["provider"],
                "model": r["model"],
                "latency_ms": r["latency_ms"],
                "cache_hit": r["cache_hit"],
                "cache_type": r["cache_type"],
                "fallback_used": r["fallback_used"],
                "guardrail_action": r["guardrail_action"],
                "error_code": r["error_code"],
                "input_tokens": r["input_tokens"],
                "output_tokens": r["output_tokens"],
                "total_tokens": r["total_tokens"],
                "cost_inr": str(r["cost_inr"]) if r["cost_inr"] is not None else None,
                "created_at": r["created_at"].isoformat(),
                "completed_at": r["completed_at"].isoformat() if r["completed_at"] else None,
            }
            for r in rows
        ],
    }


@router.get("/traces/{trace_id}")
async def get_trace_detail(
    trace_id: uuid.UUID,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    engine = _engine(request)
    async with engine.connect() as conn:
        req = (
            (
                await conn.execute(
                    sa.select(usage_requests, teams.c.name.label("team_name"))
                    .join_from(usage_requests, teams)
                    .where(usage_requests.c.id == trace_id)
                )
            )
            .mappings()
            .one_or_none()
        )
        if req is None:
            raise ApiError(404, "trace_not_found", "Trace not found.")
        resolve_team_scope(user, req["team_id"])
        attempts = (
            (
                await conn.execute(
                    sa.select(usage_attempts)
                    .where(usage_attempts.c.request_id == trace_id)
                    .order_by(usage_attempts.c.attempt_number.asc())
                )
            )
            .mappings()
            .all()
        )
        events = (
            (
                await conn.execute(
                    sa.select(guardrail_events).where(
                        guardrail_events.c.request_id == req["client_request_id"],
                        guardrail_events.c.team_id == req["team_id"],
                    )
                )
            )
            .mappings()
            .all()
        )

    return {
        "id": str(req["id"]),
        "team_id": str(req["team_id"]),
        "team_name": req["team_name"],
        "client_request_id": req["client_request_id"],
        "stream": req["stream"],
        "status": req["status"],
        "requested_model": req["requested_model"],
        "provider": req["provider"],
        "model": req["model"],
        "latency_ms": req["latency_ms"],
        "cache_hit": req["cache_hit"],
        "cache_type": req["cache_type"],
        "fallback_used": req["fallback_used"],
        "guardrail_action": req["guardrail_action"],
        "error_code": req["error_code"],
        "input_tokens": req["input_tokens"],
        "output_tokens": req["output_tokens"],
        "total_tokens": req["total_tokens"],
        "cost_inr": str(req["cost_inr"]) if req["cost_inr"] is not None else None,
        "created_at": req["created_at"].isoformat(),
        "completed_at": req["completed_at"].isoformat() if req["completed_at"] else None,
        "attempts": [
            {
                "id": str(a["id"]),
                "attempt_number": a["attempt_number"],
                "provider": a["provider"],
                "model": a["model"],
                "reported_model": a["reported_model"],
                "status": a["status"],
                "error_kind": a["error_kind"],
                "input_tokens": a["input_tokens"],
                "output_tokens": a["output_tokens"],
                "total_tokens": a["total_tokens"],
                "cost_inr": str(a["cost_inr"]) if a["cost_inr"] is not None else None,
                "cost_basis": a["cost_basis"],
                "created_at": a["created_at"].isoformat(),
                "dispatched_at": a["dispatched_at"].isoformat() if a["dispatched_at"] else None,
                "completed_at": a["completed_at"].isoformat() if a["completed_at"] else None,
            }
            for a in attempts
        ],
        "guardrail_events": [
            {
                "id": str(e["id"]),
                "event_type": e["event_type"],
                "action": e["action"],
                "summary": e["summary"],
                "created_at": e["created_at"].isoformat(),
            }
            for e in events
        ],
    }


@router.get("/usage")
async def get_usage_analytics(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
    provider: Annotated[str | None, Query()] = None,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> dict[str, Any]:
    scoped_team = resolve_team_scope(user, team_id)
    from datetime import timedelta

    since = datetime.now(UTC) - timedelta(days=days)
    filters: list[Any] = [usage_attempts.c.created_at >= since]
    if scoped_team is not None:
        filters.append(usage_attempts.c.team_id == scoped_team)
    if provider:
        filters.append(usage_attempts.c.provider == provider)

    engine = _engine(request)
    async with engine.connect() as conn:
        by_model = (
            (
                await conn.execute(
                    sa.select(
                        usage_attempts.c.provider,
                        usage_attempts.c.model,
                        sa.func.count().label("attempts"),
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
                    .where(*filters)
                    .group_by(usage_attempts.c.provider, usage_attempts.c.model)
                    .order_by(sa.desc("cost_inr"))
                )
            )
            .mappings()
            .all()
        )
        by_team = (
            (
                await conn.execute(
                    sa.select(
                        teams.c.id.label("team_id"),
                        teams.c.name.label("team_name"),
                        teams.c.budget_inr,
                        teams.c.token_budget,
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.total_tokens), 0).label(
                            "total_tokens"
                        ),
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                            "cost_inr"
                        ),
                    )
                    .join_from(usage_attempts, teams)
                    .where(*filters)
                    .group_by(teams.c.id, teams.c.name, teams.c.budget_inr, teams.c.token_budget)
                    .order_by(sa.desc("cost_inr"))
                )
            )
            .mappings()
            .all()
        )
    return {
        "currency": "INR",
        "days": days,
        "by_model": [
            {
                "provider": r["provider"],
                "model": r["model"],
                "attempts": int(r["attempts"]),
                "input_tokens": int(r["input_tokens"]),
                "output_tokens": int(r["output_tokens"]),
                "total_tokens": int(r["total_tokens"]),
                "cost_inr": str(Decimal(r["cost_inr"])),
            }
            for r in by_model
        ],
        "by_team": [
            {
                "team_id": str(r["team_id"]),
                "team_name": r["team_name"],
                "budget_inr": str(r["budget_inr"]) if r["budget_inr"] is not None else None,
                "token_budget": r["token_budget"],
                "total_tokens": int(r["total_tokens"]),
                "cost_inr": str(Decimal(r["cost_inr"])),
            }
            for r in by_team
        ],
    }
