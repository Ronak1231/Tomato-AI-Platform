"""MCP (Model Context Protocol) server over HTTP (/mcp) and stdio (`python -m gateway.mcp_server`).

Supports JSON-RPC 2.0 `initialize`, `ping`, `tools/list`, and `tools/call` with real
PostgreSQL spend/usage analytics, timezone-aware day boundaries (default UTC), and RBAC.
"""

import asyncio
import json
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sqlalchemy as sa
from fastapi import APIRouter, Request, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway import __version__
from gateway.auth import authenticate
from gateway.config import Settings, get_settings
from gateway.control_auth import UserRecord, UserStore, _client_ip, decode_token
from gateway.db import KeyRecord, teams
from gateway.dependencies import create_engine
from gateway.errors import ApiError
from gateway.ratelimit import enforce_named_rate_limit
from gateway.usage import usage_attempts, usage_requests

router = APIRouter(tags=["mcp"])

MCP_PROTOCOL_VERSION = "2024-11-05"


@dataclass(frozen=True)
class McpPrincipal:
    role: Literal["admin", "team_user"]
    team_id: uuid.UUID | None
    actor: str


class McpAnalyticsStore(Protocol):
    async def top_spending_team(
        self,
        *,
        start_utc: datetime,
        end_utc: datetime,
        team_scope: uuid.UUID | None,
    ) -> dict[str, Any]: ...

    async def team_spend_summary(
        self,
        *,
        start_utc: datetime,
        end_utc: datetime,
        team_scope: uuid.UUID | None,
    ) -> list[dict[str, Any]]: ...

    async def provider_usage_breakdown(
        self,
        *,
        start_utc: datetime,
        end_utc: datetime,
        team_scope: uuid.UUID | None,
    ) -> list[dict[str, Any]]: ...


class SqlMcpAnalyticsStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def top_spending_team(
        self,
        *,
        start_utc: datetime,
        end_utc: datetime,
        team_scope: uuid.UUID | None,
    ) -> dict[str, Any]:
        rows = await self.team_spend_summary(
            start_utc=start_utc, end_utc=end_utc, team_scope=team_scope
        )
        ranked = sorted(
            rows,
            key=lambda item: (Decimal(item["spend_inr"]), int(item["total_tokens"])),
            reverse=True,
        )
        if not ranked or Decimal(ranked[0]["spend_inr"]) <= 0:
            return {
                "winner": ranked[0] if ranked else None,
                "leaderboard": ranked[:10],
                "summary": "No positive INR spend was recorded in the requested window.",
            }
        winner = ranked[0]
        return {
            "winner": winner,
            "leaderboard": ranked[:10],
            "summary": (
                f"{winner['team_name']} spent the most at INR {winner['spend_inr']} "
                f"across {winner['requests']} requests ({winner['total_tokens']} tokens)."
            ),
        }

    async def team_spend_summary(
        self,
        *,
        start_utc: datetime,
        end_utc: datetime,
        team_scope: uuid.UUID | None,
    ) -> list[dict[str, Any]]:
        team_filter = [teams.c.id == team_scope] if team_scope is not None else []
        attempt_filters = [
            usage_attempts.c.created_at >= start_utc,
            usage_attempts.c.created_at < end_utc,
        ]
        req_filters = [
            usage_requests.c.created_at >= start_utc,
            usage_requests.c.created_at < end_utc,
        ]
        if team_scope is not None:
            attempt_filters.append(usage_attempts.c.team_id == team_scope)
            req_filters.append(usage_requests.c.team_id == team_scope)

        async with self.engine.connect() as conn:
            team_rows = (await conn.execute(sa.select(teams).where(*team_filter))).mappings().all()
            spend_rows = (
                (
                    await conn.execute(
                        sa.select(
                            usage_attempts.c.team_id,
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                                "spend_inr"
                            ),
                            sa.func.coalesce(sa.func.sum(usage_attempts.c.total_tokens), 0).label(
                                "total_tokens"
                            ),
                        )
                        .where(*attempt_filters)
                        .group_by(usage_attempts.c.team_id)
                    )
                )
                .mappings()
                .all()
            )
            req_rows = (
                (
                    await conn.execute(
                        sa.select(
                            usage_requests.c.team_id,
                            sa.func.count().label("requests"),
                        )
                        .where(*req_filters)
                        .group_by(usage_requests.c.team_id)
                    )
                )
                .mappings()
                .all()
            )
        spend_map = {r["team_id"]: r for r in spend_rows}
        req_map = {r["team_id"]: int(r["requests"]) for r in req_rows}
        results: list[dict[str, Any]] = []
        for t in team_rows:
            sp = spend_map.get(t["id"])
            spend = Decimal(str(sp["spend_inr"])) if sp else Decimal(0)
            budget = Decimal(str(t["budget_inr"])) if t["budget_inr"] is not None else None
            results.append(
                {
                    "team_id": str(t["id"]),
                    "team_name": t["name"],
                    "slug": t["slug"],
                    "spend_inr": f"{spend:.4f}",
                    "total_tokens": int(sp["total_tokens"]) if sp else 0,
                    "requests": req_map.get(t["id"], 0),
                    "budget_inr": f"{budget:.2f}" if budget is not None else None,
                    "remaining_inr": f"{max(Decimal(0), budget - spend):.4f}"
                    if budget is not None
                    else None,
                }
            )
        results.sort(key=lambda r: Decimal(r["spend_inr"]), reverse=True)
        return results

    async def provider_usage_breakdown(
        self,
        *,
        start_utc: datetime,
        end_utc: datetime,
        team_scope: uuid.UUID | None,
    ) -> list[dict[str, Any]]:
        filters = [
            usage_attempts.c.created_at >= start_utc,
            usage_attempts.c.created_at < end_utc,
        ]
        if team_scope is not None:
            filters.append(usage_attempts.c.team_id == team_scope)
        async with self.engine.connect() as conn:
            rows = (
                (
                    await conn.execute(
                        sa.select(
                            usage_attempts.c.provider,
                            usage_attempts.c.model,
                            sa.func.count().label("attempts"),
                            sa.func.count()
                            .filter(usage_attempts.c.status == "failed")
                            .label("failures"),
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
        return [
            {
                "provider": r["provider"],
                "model": r["model"],
                "attempts": int(r["attempts"]),
                "failures": int(r["failures"]),
                "total_tokens": int(r["total_tokens"]),
                "cost_inr": f"{Decimal(str(r['cost_inr'])):.4f}",
            }
            for r in rows
        ]


_COMMON_TZ: dict[str, tzinfo] = {
    "utc": UTC,
    "etc/utc": UTC,
    "asia/kolkata": timezone(timedelta(hours=5, minutes=30)),
    "asia/calcutta": timezone(timedelta(hours=5, minutes=30)),
    "ist": timezone(timedelta(hours=5, minutes=30)),
}


def resolve_window(
    period: str = "yesterday",
    timezone_name: str = "UTC",
    now_utc: datetime | None = None,
) -> tuple[datetime, datetime, str]:
    """Return (start_utc, end_utc, label) for today/yesterday/last_7d/YYYY-MM-DD."""
    tz = _COMMON_TZ.get(timezone_name.strip().lower())
    if tz is None:
        try:
            tz = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {timezone_name}") from exc

    ref_utc = now_utc or datetime.now(UTC)
    local_now = ref_utc.astimezone(tz)
    today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)

    clean = (period or "yesterday").strip().lower()
    if clean == "today":
        start_local, end_local = today_start, today_start + timedelta(days=1)
    elif clean == "yesterday":
        start_local, end_local = today_start - timedelta(days=1), today_start
    elif clean in {"last_7d", "7d", "week"}:
        start_local, end_local = today_start - timedelta(days=6), today_start + timedelta(days=1)
    elif clean in {"last_30d", "30d", "month"}:
        start_local, end_local = today_start - timedelta(days=29), today_start + timedelta(days=1)
    else:
        try:
            day = datetime.strptime(clean, "%Y-%m-%d").replace(tzinfo=tz)
        except ValueError as exc:
            raise ValueError(
                "period must be 'yesterday', 'today', 'last_7d', 'last_30d', or YYYY-MM-DD"
            ) from exc
        start_local, end_local = day, day + timedelta(days=1)

    return start_local.astimezone(UTC), end_local.astimezone(UTC), clean


MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "top_spending_team",
        "description": (
            "Answer which team spent the most INR (e.g. 'Which team spent the most yesterday?') "
            "using live PostgreSQL usage accounting with timezone-aware day boundaries."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "period": {
                    "type": "string",
                    "description": "yesterday, today, last_7d, last_30d, or YYYY-MM-DD",
                    "default": "yesterday",
                },
                "timezone": {
                    "type": "string",
                    "description": "IANA timezone name, e.g. Asia/Kolkata or UTC",
                    "default": "UTC",
                },
            },
        },
    },
    {
        "name": "team_spend_summary",
        "description": "Return per-team INR spend, tokens, requests, and remaining budget.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "period": {"type": "string", "default": "last_30d"},
                "timezone": {"type": "string", "default": "UTC"},
                "team_id": {"type": "string", "description": "Optional team UUID filter"},
            },
        },
    },
    {
        "name": "provider_usage_breakdown",
        "description": "Return provider and model attempt counts, failures, tokens, and INR spend.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "period": {"type": "string", "default": "last_7d"},
                "timezone": {"type": "string", "default": "UTC"},
                "team_id": {"type": "string", "description": "Optional team UUID filter"},
            },
        },
    },
]


def _team_scope_for_principal(
    principal: McpPrincipal, requested_team_id: str | None
) -> uuid.UUID | None:
    if principal.role != "admin":
        if principal.team_id is None:
            raise PermissionError("User has no assigned team scope.")
        if requested_team_id and requested_team_id != str(principal.team_id):
            raise PermissionError("Cannot query another team's usage data.")
        return principal.team_id
    if requested_team_id:
        return uuid.UUID(requested_team_id)
    return None


async def handle_mcp_payload(
    payload: dict[str, Any],
    store: McpAnalyticsStore,
    principal: McpPrincipal,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP request; returns None for notifications."""
    req_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params") or {}

    if method == "notifications/initialized":
        return None if req_id is None else {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "tomato-ai-mcp", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "arguments must be an object"},
            }
        try:
            period = str(
                args.get("period")
                or ("yesterday" if tool_name == "top_spending_team" else "last_7d")
            )
            tz_name = str(args.get("timezone") or "UTC")
            start_utc, end_utc, label = resolve_window(period, tz_name, now_utc=now_utc)
            req_team = str(args["team_id"]) if args.get("team_id") else None
            scope = _team_scope_for_principal(principal, req_team)

            if tool_name == "top_spending_team":
                data = await store.top_spending_team(
                    start_utc=start_utc, end_utc=end_utc, team_scope=scope
                )
                data["window"] = {
                    "period": label,
                    "timezone": tz_name,
                    "start_utc": start_utc.isoformat(),
                    "end_utc": end_utc.isoformat(),
                }
                text = data["summary"]
            elif tool_name == "team_spend_summary":
                rows = await store.team_spend_summary(
                    start_utc=start_utc, end_utc=end_utc, team_scope=scope
                )
                data = {
                    "window": {"period": label, "timezone": tz_name},
                    "teams": rows,
                }
                text = json.dumps(data, indent=2)
            elif tool_name == "provider_usage_breakdown":
                rows = await store.provider_usage_breakdown(
                    start_utc=start_utc, end_utc=end_utc, team_scope=scope
                )
                data = {
                    "window": {"period": label, "timezone": tz_name},
                    "providers": rows,
                }
                text = json.dumps(data, indent=2)
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                }
        except (ValueError, PermissionError) as err:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": str(err)}],
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "isError": False,
                "content": [{"type": "text", "text": text}],
                "structuredContent": data,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


async def _authenticate_mcp(request: Request) -> tuple[McpPrincipal, KeyRecord | None]:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "unauthorized", "Bearer JWT or team API key required for MCP access.")
    raw = token.strip()
    settings: Settings = request.app.state.settings
    if raw.startswith("tap_"):
        key = await authenticate(request)
        return (
            McpPrincipal(role="team_user", team_id=key.team_id, actor=f"key:{key.team_slug}"),
            key,
        )

    payload = decode_token(settings, raw)
    from gateway.control_auth import _check_jti_revoked

    if await _check_jti_revoked(request, payload.get("jti")):
        raise ApiError(401, "token_revoked", "Session token has been revoked.")
    user_store: UserStore = request.app.state.user_store
    user_id = uuid.UUID(str(payload["sub"]))
    user: UserRecord | None = await user_store.find_by_id(user_id)
    if user is None or not user.is_active:
        raise ApiError(401, "invalid_token", "User account is inactive or missing.")
    return McpPrincipal(role=user.role, team_id=user.team_id, actor=user.email), None


@router.post("/mcp")
async def mcp_http_endpoint(request: Request) -> Response:
    """HTTP JSON-RPC 2.0 MCP endpoint for querying live Tomato platform spend & usage."""
    settings: Settings = request.app.state.settings
    await enforce_named_rate_limit(
        request,
        f"mcp_ip:{_client_ip(request)}",
        settings.mcp_ip_rpm,
        fail_policy="degraded_local",
    )
    principal, key_record = await _authenticate_mcp(request)
    mcp_limit = settings.mcp_rpm
    if key_record is not None and key_record.rpm is not None:
        mcp_limit = min(mcp_limit, key_record.rpm)
    bucket = (
        f"mcp:team:{principal.team_id}"
        if principal.team_id is not None
        else f"mcp:actor:{principal.actor}"
    )
    rl_headers = await enforce_named_rate_limit(
        request, bucket, mcp_limit, fail_policy="degraded_local"
    )
    try:
        payload = await request.json()
    except Exception:
        return Response(
            content=json.dumps(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}
            ),
            status_code=400,
            media_type="application/json",
            headers=rl_headers,
        )
    if not isinstance(payload, dict):
        return Response(
            content=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                }
            ),
            status_code=400,
            media_type="application/json",
            headers=rl_headers,
        )
    store: McpAnalyticsStore = request.app.state.mcp_store
    reply = await handle_mcp_payload(payload, store, principal)
    if reply is None:
        return Response(status_code=202, headers=rl_headers)
    return Response(
        content=json.dumps(reply),
        status_code=200,
        media_type="application/json",
        headers=rl_headers,
    )


async def run_stdio_server(
    store: McpAnalyticsStore | None = None,
    principal: McpPrincipal | None = None,
) -> None:
    """Run an MCP server over newline-delimited JSON-RPC on stdin/stdout."""
    engine: AsyncEngine | None = None
    active_store = store
    if active_store is None:
        engine = create_engine(get_settings())
        active_store = SqlMcpAnalyticsStore(engine)
    active_principal = principal or McpPrincipal(role="admin", team_id=None, actor="stdio-admin")

    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue
            reply = await handle_mcp_payload(payload, active_store, active_principal)
            if reply is not None:
                sys.stdout.write(json.dumps(reply) + "\n")
                sys.stdout.flush()
    finally:
        if engine is not None:
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run_stdio_server())
