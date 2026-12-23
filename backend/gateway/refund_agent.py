"""M9 Reference Refund-Resolution Agent.

Demonstrates Tomato AI Platform end-to-end:
- Calls LLMs ONLY through the Tomato gateway's OpenAI-compatible /v1/chat/completions endpoint
  (never calls OpenAI/Groq/other providers directly).
- Uses tool calls (`lookup_order`, `check_refund_policy`, `issue_refund`, `escalate_ticket`).
- Demonstrates routing, fallback, PII redaction, usage/INR cost tracking, and trace visibility.
"""

import json
import uuid
from decimal import Decimal
from typing import Annotated, Any

import httpx2
import sqlalchemy as sa
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.control_auth import UserRecord, UserStore, require_user
from gateway.db import metadata
from gateway.errors import ApiError

refund_orders = sa.Table(
    "refund_orders",
    metadata,
    sa.Column("order_id", sa.String(64), primary_key=True),
    sa.Column("customer_name", sa.String(200), nullable=False),
    sa.Column("customer_email", sa.String(254), nullable=False),
    sa.Column("amount_inr", sa.Numeric(12, 2), nullable=False),
    sa.Column("status", sa.String(32), nullable=False),
    sa.Column("item_name", sa.String(200), nullable=False),
    sa.Column("reason", sa.Text, nullable=False, server_default=""),
    sa.Column("resolution_note", sa.Text, nullable=False, server_default=""),
    sa.Column("days_since_delivery", sa.Integer, nullable=False, server_default="0"),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

SEED_ORDERS: tuple[dict[str, Any], ...] = (
    {
        "order_id": "ORD-1001",
        "customer_name": "Aarav Sharma",
        "customer_email": "aarav@example.in",
        "amount_inr": Decimal("649.00"),
        "status": "delivered",
        "item_name": "Artisan Margherita Pizza & Garlic Bread",
        "reason": "Order arrived cold and 55 minutes late.",
        "resolution_note": "",
        "days_since_delivery": 0,
    },
    {
        "order_id": "ORD-1002",
        "customer_name": "Priya Nair",
        "customer_email": "priya@example.in",
        "amount_inr": Decimal("12999.00"),
        "status": "delivered",
        "item_name": "Smart Espresso Machine Mini",
        "reason": "Heating element stopped working on day 3.",
        "resolution_note": "",
        "days_since_delivery": 3,
    },
    {
        "order_id": "ORD-1003",
        "customer_name": "Vikram Rao",
        "customer_email": "vikram@example.in",
        "amount_inr": Decimal("1499.00"),
        "status": "delivered",
        "item_name": "Ceramic Pour-Over Kit",
        "reason": "Changed mind after 45 days.",
        "resolution_note": "",
        "days_since_delivery": 45,
    },
    {
        "order_id": "ORD-1004",
        "customer_name": "Meera Iyer",
        "customer_email": "meera@example.in",
        "amount_inr": Decimal("890.00"),
        "status": "delivered",
        "item_name": "Cold Brew Pack (6 bottles)",
        "reason": "2 of 6 bottles missing from sealed package.",
        "resolution_note": "",
        "days_since_delivery": 1,
    },
    {
        "order_id": "ORD-1005",
        "customer_name": "Rohan Verma",
        "customer_email": "rohan@example.in",
        "amount_inr": Decimal("450.00"),
        "status": "refund_requested",
        "item_name": "Matcha Tasting Box",
        "reason": "Charged twice on UPI during checkout.",
        "resolution_note": "",
        "days_since_delivery": 0,
    },
)

REFUND_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Fetch order details by order_id from the Tomato orders database.",
            "parameters": {
                "type": "object",
                "required": ["order_id"],
                "properties": {"order_id": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_refund_policy",
            "description": (
                "Evaluate Tomato refund eligibility based on amount_inr, days_since_delivery, "
                "and complaint reason."
            ),
            "parameters": {
                "type": "object",
                "required": ["order_id"],
                "properties": {"order_id": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund",
            "description": "Approve and execute a refund in INR for an eligible order.",
            "parameters": {
                "type": "object",
                "required": ["order_id", "refund_amount_inr", "note"],
                "properties": {
                    "order_id": {"type": "string"},
                    "refund_amount_inr": {"type": "number"},
                    "note": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "escalate_ticket",
            "description": (
                "Escalate high-value (> 2000 INR) or policy-exception refund requests to a "
                "senior human agent."
            ),
            "parameters": {
                "type": "object",
                "required": ["order_id", "reason"],
                "properties": {"order_id": {"type": "string"}, "reason": {"type": "string"}},
            },
        },
    },
]


async def ensure_seed_orders(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        count = int((await conn.scalar(sa.select(sa.func.count()).select_from(refund_orders))) or 0)
        if count == 0:
            await conn.execute(refund_orders.insert(), list(SEED_ORDERS))


async def execute_refund_tool(
    engine: AsyncEngine, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    order_id = str(arguments.get("order_id", "")).strip().upper()
    async with engine.begin() as conn:
        order = (
            (
                await conn.execute(
                    sa.select(refund_orders).where(refund_orders.c.order_id == order_id)
                )
            )
            .mappings()
            .one_or_none()
        )
        if order is None:
            return {"error": f"Order {order_id} not found."}

        amount = Decimal(order["amount_inr"])
        days = int(order["days_since_delivery"])

        if name == "lookup_order":
            return {
                "order_id": order["order_id"],
                "customer_name": order["customer_name"],
                "item_name": order["item_name"],
                "amount_inr": float(amount),
                "status": order["status"],
                "days_since_delivery": days,
                "reason": order["reason"],
            }

        if name == "check_refund_policy":
            if days > 14:
                return {
                    "eligible": False,
                    "policy": "OUTSIDE_14_DAY_WINDOW",
                    "max_auto_refund_inr": 0.0,
                    "requires_escalation": False,
                }
            if amount > Decimal("2000"):
                return {
                    "eligible": True,
                    "policy": "HIGH_VALUE_ESCALATION_REQUIRED",
                    "max_auto_refund_inr": 0.0,
                    "requires_escalation": True,
                }
            if "missing" in order["reason"].lower() and "2 of 6" in order["reason"].lower():
                partial = round(float(amount) * (2.0 / 6.0), 2)
                return {
                    "eligible": True,
                    "policy": "PARTIAL_MISSING_ITEMS",
                    "max_auto_refund_inr": partial,
                    "requires_escalation": False,
                }
            return {
                "eligible": True,
                "policy": "AUTO_FULL_REFUND",
                "max_auto_refund_inr": float(amount),
                "requires_escalation": False,
            }

        if name == "issue_refund":
            if order["status"] == "refunded":
                return {"error": "Order has already been refunded."}
            req_amt = Decimal(str(arguments.get("refund_amount_inr", 0)))
            if req_amt <= 0 or req_amt > amount or amount > Decimal("2000") or days > 14:
                return {
                    "error": "Safety check failed: refund violates automatic approval cap/window."
                }
            note = str(arguments.get("note", "Approved by Tomato Refund Agent"))[:500]
            await conn.execute(
                refund_orders.update()
                .where(refund_orders.c.order_id == order_id)
                .values(status="refunded", resolution_note=f"Refunded INR {req_amt}: {note}")
            )
            return {"status": "refunded", "order_id": order_id, "refunded_inr": float(req_amt)}

        if name == "escalate_ticket":
            reason = str(arguments.get("reason", "Manual review required"))[:500]
            await conn.execute(
                refund_orders.update()
                .where(refund_orders.c.order_id == order_id)
                .values(status="escalated", resolution_note=f"Escalated: {reason}")
            )
            return {"status": "escalated", "order_id": order_id, "reason": reason}

    return {"error": f"Unknown tool: {name}"}


class RefundResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(min_length=3, max_length=64)
    customer_message: str = Field(min_length=1, max_length=2000)
    team_api_key: str = Field(min_length=20, max_length=200)
    model: str = Field(default="auto", min_length=1, max_length=200)
    chaos_fail_provider: str | None = None


async def run_refund_agent(
    app: Any,
    engine: AsyncEngine,
    body: RefundResolveRequest,
) -> dict[str, Any]:
    """Runs the refund-resolution loop calling ONLY the Tomato gateway HTTP API."""
    await ensure_seed_orders(engine)
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "You are Tomato Refund-Resolution Agent. Always call lookup_order and "
                "check_refund_policy before taking action. Follow policy strictly: issue_refund "
                "only when eligible without escalation; escalate_ticket when high-value "
                "escalation is required; decline politely when outside the 14-day window."
            ),
        },
        {
            "role": "user",
            "content": f"Order {body.order_id}: {body.customer_message}",
        },
    ]
    tool_trace: list[dict[str, Any]] = []
    request_ids: list[str] = []
    total_tokens = 0

    headers: dict[str, str] = {"Authorization": f"Bearer {body.team_api_key}"}
    if body.chaos_fail_provider:
        headers["X-Tomato-Chaos"] = f"fail-provider={body.chaos_fail_provider}"

    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://tomato.gateway") as client:
        final_answer = ""
        for step in range(5):
            req_id = f"refund-{uuid.uuid4().hex[:12]}"
            request_ids.append(req_id)
            resp = await client.post(
                "/v1/chat/completions",
                json={"model": body.model, "messages": messages, "tools": REFUND_TOOLS},
                headers={**headers, "X-Request-ID": req_id},
            )
            if resp.status_code != 200:
                detail = (
                    resp.json().get("error", {})
                    if resp.headers.get("content-type", "").startswith("application/json")
                    else {}
                )
                raise ApiError(
                    resp.status_code,
                    detail.get("code", "gateway_error"),
                    detail.get("message", "Gateway request failed."),
                )
            data = resp.json()
            usage = data.get("usage") or {}
            total_tokens += int(usage.get("total_tokens", 0))
            msg = data["choices"][0]["message"]
            messages.append(msg)
            calls = msg.get("tool_calls") or []
            if not calls:
                final_answer = msg.get("content") or ""
                break
            for call in calls:
                fn = call["function"]
                args = json.loads(fn["arguments"]) if fn.get("arguments") else {}
                result = await execute_refund_tool(engine, fn["name"], args)
                tool_trace.append(
                    {"step": step + 1, "tool": fn["name"], "arguments": args, "result": result}
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(result),
                    }
                )

    async with engine.connect() as conn:
        updated_order = (
            (
                await conn.execute(
                    sa.select(refund_orders).where(
                        refund_orders.c.order_id == body.order_id.strip().upper()
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
    return {
        "order_id": body.order_id.strip().upper(),
        "final_answer": final_answer,
        "order_status": updated_order["status"] if updated_order else None,
        "resolution_note": updated_order["resolution_note"] if updated_order else None,
        "tool_calls": tool_trace,
        "gateway_request_ids": request_ids,
        "total_tokens": total_tokens,
    }


router = APIRouter(prefix="/admin/v1/refund-agent", tags=["refund-agent"])


@router.get("/orders")
async def list_refund_orders(
    request: Request,
    _: Annotated[UserRecord, Depends(require_user)],
) -> list[dict[str, Any]]:
    engine: AsyncEngine = request.app.state.engine
    await ensure_seed_orders(engine)
    async with engine.connect() as conn:
        rows = (
            (await conn.execute(sa.select(refund_orders).order_by(refund_orders.c.order_id.asc())))
            .mappings()
            .all()
        )
    return [
        {
            "order_id": r["order_id"],
            "customer_name": r["customer_name"],
            "customer_email": r["customer_email"],
            "amount_inr": str(r["amount_inr"]),
            "status": r["status"],
            "item_name": r["item_name"],
            "reason": r["reason"],
            "resolution_note": r["resolution_note"],
            "days_since_delivery": r["days_since_delivery"],
        }
        for r in rows
    ]


@router.post("/resolve")
async def resolve_refund_endpoint(
    body: RefundResolveRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    engine: AsyncEngine = request.app.state.engine
    result = await run_refund_agent(request.app, engine, body)
    store: UserStore = request.app.state.user_store
    await store.write_audit(
        user,
        "refund_agent.resolve",
        "refund_order",
        result["order_id"],
        {"status": result["order_status"], "request_ids": result["gateway_request_ids"]},
    )
    return result


@router.post("/reset")
async def reset_refund_orders(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, str]:
    engine: AsyncEngine = request.app.state.engine
    async with engine.begin() as conn:
        await conn.execute(refund_orders.delete())
        await conn.execute(refund_orders.insert(), list(SEED_ORDERS))
    store: UserStore = request.app.state.user_store
    await store.write_audit(user, "refund_agent.reset", "refund_orders", "all")
    return {"status": "reset"}
