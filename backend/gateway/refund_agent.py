"""M9 Reference Refund-Resolution Agent.

Demonstrates Tomato AI Platform end-to-end:
- Calls LLMs ONLY through the Tomato gateway's OpenAI-compatible /v1/chat/completions endpoint
  (never calls OpenAI/Groq/other providers directly).
- Uses tool calls (`lookup_order`, `check_refund_policy`, `issue_refund`, `escalate_ticket`).
- Demonstrates routing, fallback, PII redaction, usage/INR cost tracking, and trace visibility.
"""

import hmac
import json
import re
import uuid
import weakref
from decimal import Decimal
from typing import Annotated, Any, Literal

import httpx2
import sqlalchemy as sa
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.auth import hash_key, require_pepper
from gateway.config import KNOWN_PROVIDERS
from gateway.control_auth import UserRecord, UserStore, require_admin, require_user
from gateway.db import TeamStore, metadata
from gateway.errors import ApiError

_KEY_RE = re.compile(r"tap_([0-9a-f]{12})_[A-Za-z0-9_-]{43}")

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
        "status": "refund_requested",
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
        "status": "refund_requested",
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
        "reason": "",
        "resolution_note": "Delivered cleanly 45 days ago — no refund requested.",
        "days_since_delivery": 45,
    },
    {
        "order_id": "ORD-1004",
        "customer_name": "Meera Iyer",
        "customer_email": "meera@example.in",
        "amount_inr": Decimal("890.00"),
        "status": "refund_requested",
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
    {
        "order_id": "ORD-1006",
        "customer_name": "Karan Malhotra",
        "customer_email": "karan@example.in",
        "amount_inr": Decimal("799.00"),
        "status": "delivered",
        "item_name": "Stainless Milk Frother",
        "reason": "",
        "resolution_note": "Completed — delivered on time with no issue.",
        "days_since_delivery": 2,
    },
    {
        "order_id": "ORD-1007",
        "customer_name": "Ananya Deshmukh",
        "customer_email": "ananya@example.in",
        "amount_inr": Decimal("1150.00"),
        "status": "refund_requested",
        "item_name": "Truffle Mushroom Pasta & Garlic Knots",
        "reason": "Wrong non-vegan dish delivered despite allergy note.",
        "resolution_note": "",
        "days_since_delivery": 0,
    },
    {
        "order_id": "ORD-1008",
        "customer_name": "Siddharth Joshi",
        "customer_email": "siddharth@example.in",
        "amount_inr": Decimal("4250.00"),
        "status": "refund_requested",
        "item_name": "Precision Conical Burr Grinder",
        "reason": "Motor stalled and burned smell appeared after 4 days.",
        "resolution_note": "",
        "days_since_delivery": 4,
    },
    {
        "order_id": "ORD-1009",
        "customer_name": "Neha Kapoor",
        "customer_email": "neha@example.in",
        "amount_inr": Decimal("920.00"),
        "status": "refund_requested",
        "item_name": "Single-Origin Roast Trio",
        "reason": "Ordered extra pack by mistake, asking for refund after 21 days.",
        "resolution_note": "",
        "days_since_delivery": 21,
    },
    {
        "order_id": "ORD-1010",
        "customer_name": "Kabir Mehta",
        "customer_email": "kabir@example.in",
        "amount_inr": Decimal("1250.00"),
        "status": "refunded",
        "item_name": "Bamboo Matcha Whisk Set",
        "reason": "Arrived with cracked ceramic bowl.",
        "resolution_note": "Refunded INR 1250.00: Instant replacement unavailable.",
        "days_since_delivery": 2,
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


_SEEDED_ENGINES: weakref.WeakSet[AsyncEngine] = weakref.WeakSet()


async def ensure_seed_orders(engine: AsyncEngine) -> None:
    if engine in _SEEDED_ENGINES:
        return
    async with engine.begin() as conn:
        count = int((await conn.scalar(sa.select(sa.func.count()).select_from(refund_orders))) or 0)
        if count == 0:
            await conn.execute(refund_orders.insert(), list(SEED_ORDERS))
    _SEEDED_ENGINES.add(engine)


def _evaluate_policy(order: Any) -> dict[str, Any]:
    if order["status"] in ("refunded", "escalated"):
        return {
            "eligible": False,
            "policy": "ALREADY_RESOLVED",
            "max_auto_refund_inr": Decimal("0"),
            "requires_escalation": False,
        }
    amount = Decimal(order["amount_inr"])
    days = int(order["days_since_delivery"])
    if days > 14:
        return {
            "eligible": False,
            "policy": "OUTSIDE_14_DAY_WINDOW",
            "max_auto_refund_inr": Decimal("0"),
            "requires_escalation": False,
        }
    reason = str(order["reason"] or "").strip()
    if order["status"] == "delivered" and not reason:
        return {
            "eligible": False,
            "policy": "NO_REFUND_REQUESTED",
            "max_auto_refund_inr": Decimal("0"),
            "requires_escalation": False,
        }
    if amount > Decimal("2000"):
        return {
            "eligible": True,
            "policy": "HIGH_VALUE_ESCALATION_REQUIRED",
            "max_auto_refund_inr": Decimal("0"),
            "requires_escalation": True,
        }
    if "missing" in reason.lower() and "2 of 6" in reason.lower():
        partial = (amount * Decimal("2") / Decimal("6")).quantize(Decimal("0.01"))
        return {
            "eligible": True,
            "policy": "PARTIAL_MISSING_ITEMS",
            "max_auto_refund_inr": partial,
            "requires_escalation": False,
        }
    return {
        "eligible": True,
        "policy": "AUTO_FULL_REFUND",
        "max_auto_refund_inr": amount,
        "requires_escalation": False,
    }


async def execute_refund_tool(
    engine: AsyncEngine,
    name: str,
    arguments: dict[str, Any],
    *,
    allowed_order_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        return {"error": "Tool arguments must be a JSON object."}
    order_id = str(arguments.get("order_id", "")).strip().upper()
    if not order_id:
        return {"error": "order_id is required."}
    if allowed_order_id is not None and order_id != allowed_order_id.strip().upper():
        return {"error": "Security check failed: tool cannot access a different order_id."}

    async with engine.begin() as conn:
        query = sa.select(refund_orders).where(refund_orders.c.order_id == order_id)
        if name in ("issue_refund", "escalate_ticket"):
            query = query.with_for_update()
        order = (await conn.execute(query)).mappings().one_or_none()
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
            policy = _evaluate_policy(order)
            return {
                "eligible": policy["eligible"],
                "policy": policy["policy"],
                "max_auto_refund_inr": float(policy["max_auto_refund_inr"]),
                "requires_escalation": policy["requires_escalation"],
            }

        if name == "issue_refund":
            if order["status"] in ("refunded", "escalated"):
                return {"error": f"Order cannot be refunded in status '{order['status']}'."}
            policy = _evaluate_policy(order)
            if not policy["eligible"] or policy["requires_escalation"]:
                return {"error": "Safety check failed: order is not eligible for auto-refund."}
            try:
                req_amt = Decimal(str(arguments.get("refund_amount_inr", 0)))
            except Exception:
                return {"error": "Invalid refund_amount_inr value."}
            max_allowed: Decimal = policy["max_auto_refund_inr"]
            if req_amt <= 0 or req_amt > max_allowed:
                return {
                    "error": f"Safety check failed: refund exceeds policy cap INR {max_allowed}."
                }
            note = str(arguments.get("note", "Approved by Tomato Refund Agent"))[:500]
            await conn.execute(
                refund_orders.update()
                .where(refund_orders.c.order_id == order_id)
                .values(status="refunded", resolution_note=f"Refunded INR {req_amt}: {note}")
            )
            return {"status": "refunded", "order_id": order_id, "refunded_inr": float(req_amt)}

        if name == "escalate_ticket":
            if order["status"] in ("refunded", "escalated"):
                return {"error": f"Order cannot be escalated in status '{order['status']}'."}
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
        if body.chaos_fail_provider not in KNOWN_PROVIDERS:
            raise ApiError(400, "invalid_chaos_header", "Unknown chaos provider.")
        headers["X-Tomato-Chaos"] = f"fail-provider={body.chaos_fail_provider}"

    target_order_id = body.order_id.strip().upper()

    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://tomato.gateway") as client:
        final_answer = ""
        for step in range(5):
            req_id = f"refund-{uuid.uuid4().hex[:12]}"
            request_ids.append(req_id)
            resp = await client.post(
                "/v1/chat/completions",
                json={
                    "model": body.model,
                    "messages": messages,
                    "tools": REFUND_TOOLS,
                    "max_tokens": 512,
                },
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
            calls = msg.get("tool_calls") or []
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": msg.get("content"),
            }
            if calls:
                assistant_msg["tool_calls"] = calls
            messages.append(assistant_msg)
            if not calls:
                final_answer = msg.get("content") or ""
                break
            for call in calls:
                fn = call["function"]
                try:
                    args = json.loads(fn["arguments"]) if fn.get("arguments") else {}
                except json.JSONDecodeError:
                    args = {}
                result = await execute_refund_tool(
                    engine, fn["name"], args, allowed_order_id=target_order_id
                )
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


class CreateMockOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str | None = Field(default=None, min_length=3, max_length=64)
    customer_name: str = Field(min_length=1, max_length=200)
    customer_email: str = Field(default="customer@example.in", min_length=3, max_length=254)
    item_name: str = Field(min_length=1, max_length=200)
    amount_inr: Decimal = Field(gt=0, le=Decimal("1000000"))
    status: Literal["refund_requested", "delivered"] = "refund_requested"
    reason: str = Field(default="", max_length=1000)
    days_since_delivery: int = Field(default=0, ge=0, le=3650)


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


@router.post("/orders", status_code=201)
async def create_mock_order(
    body: CreateMockOrderRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    order_id = (
        body.order_id.strip().upper()
        if body.order_id and body.order_id.strip()
        else f"ORD-{uuid.uuid4().hex[:6].upper()}"
    )
    if not re.fullmatch(r"[A-Z0-9_-]{3,64}", order_id):
        raise ApiError(400, "invalid_order_id", "Order ID must contain only A-Z, 0-9, - or _.")
    engine: AsyncEngine = request.app.state.engine
    await ensure_seed_orders(engine)
    clean_reason = body.reason.strip()
    if body.status == "refund_requested" and not clean_reason:
        clean_reason = "Customer requested a refund for this order."
    resolution_note = (
        "Completed — delivered with no refund requested."
        if body.status == "delivered" and not clean_reason
        else ""
    )
    async with engine.begin() as conn:
        existing = (
            await conn.execute(
                sa.select(refund_orders.c.order_id).where(refund_orders.c.order_id == order_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise ApiError(409, "order_exists", f"Order {order_id} already exists.")
        await conn.execute(
            refund_orders.insert().values(
                order_id=order_id,
                customer_name=body.customer_name.strip(),
                customer_email=body.customer_email.strip().lower(),
                amount_inr=body.amount_inr.quantize(Decimal("0.01")),
                status=body.status,
                item_name=body.item_name.strip(),
                reason=clean_reason,
                resolution_note=resolution_note,
                days_since_delivery=body.days_since_delivery,
            )
        )
    await request.app.state.user_store.write_audit(
        user, "refund_agent.create_order", "refund_order", order_id, {"status": body.status}
    )
    return {
        "order_id": order_id,
        "customer_name": body.customer_name.strip(),
        "customer_email": body.customer_email.strip().lower(),
        "amount_inr": str(body.amount_inr.quantize(Decimal("0.01"))),
        "status": body.status,
        "item_name": body.item_name.strip(),
        "reason": clean_reason,
        "resolution_note": resolution_note,
        "days_since_delivery": body.days_since_delivery,
    }


@router.post("/resolve")
async def resolve_refund_endpoint(
    body: RefundResolveRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    match = _KEY_RE.fullmatch(body.team_api_key.strip())
    if match is None:
        raise ApiError(400, "invalid_api_key", "Malformed Team API key.")
    store_teams: TeamStore = request.app.state.store
    record = await store_teams.find_key(match[1])
    digest = hash_key(body.team_api_key.strip(), require_pepper(request.app.state.settings))
    if record is None or not hmac.compare_digest(digest, record.key_hash):
        raise ApiError(401, "invalid_api_key", "Invalid Team API key.")
    if not record.key_active or not record.team_active:
        raise ApiError(403, "api_key_revoked", "API key or team is inactive.")
    if user.role != "admin" and record.team_id != user.team_id:
        raise ApiError(403, "forbidden", "Cannot execute agent with another team's API key.")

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
    admin: Annotated[UserRecord, Depends(require_admin)],
) -> dict[str, str]:
    engine: AsyncEngine = request.app.state.engine
    async with engine.begin() as conn:
        await conn.execute(refund_orders.delete())
        await conn.execute(refund_orders.insert(), list(SEED_ORDERS))
    store: UserStore = request.app.state.user_store
    await store.write_audit(admin, "refund_agent.reset", "refund_orders", "all")
    return {"status": "reset"}
