"""M8 Control Plane API: teams, API keys, providers, pricing, budgets, cache, guardrails, users."""

import re
import secrets
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.auth import generate_key, hash_key, require_pepper
from gateway.cache import SemanticCache
from gateway.config import KNOWN_PROVIDERS, ProviderName, RouteCatalogEntry, Settings
from gateway.control_auth import (
    Role,
    UserRecord,
    UserStore,
    hash_password_async,
    require_admin,
    require_user,
    resolve_team_scope,
)
from gateway.db import api_keys, metadata, teams
from gateway.errors import ApiError
from gateway.guardrails import guardrail_events
from gateway.providers import ProviderRegistry, apply_provider_overrides
from gateway.ratelimit import enforce_named_rate_limit
from gateway.routing import RoutingPolicy
from gateway.usage import budget_events, budget_month, usage_attempts

provider_configs = sa.Table(
    "provider_configs",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("provider", sa.String(40), nullable=False, unique=True),
    sa.Column("is_enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("base_url", sa.String(500)),
    sa.Column("models", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    sa.Column("catalog", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

router = APIRouter(prefix="/admin/v1", tags=["control-plane"])


def _engine(request: Request) -> AsyncEngine:
    return request.app.state.engine  # type: ignore[no-any-return]


def _user_store(request: Request) -> UserStore:
    return request.app.state.user_store  # type: ignore[no-any-return]


class CreateTeamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"^[a-z0-9-]+$")
    rpm: int | None = Field(default=60, ge=1, le=1_000_000)
    budget_inr: float | None = Field(default=100.0, ge=0, le=1_000_000_000)
    token_budget: int | None = Field(default=None, ge=0, le=10_000_000_000)
    routing_policy: RoutingPolicy | None = None
    default_provider: ProviderName | None = None
    default_model: str | None = Field(default=None, max_length=200)
    blocked_topics: list[str] = Field(default_factory=list)
    guardrail_config: dict[str, Any] = Field(default_factory=dict)


class UpdateTeamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    is_active: bool | None = None
    rpm: int | None = Field(default=None, ge=1, le=1_000_000)
    budget_inr: float | None = Field(default=None, ge=0, le=1_000_000_000)
    token_budget: int | None = Field(default=None, ge=0, le=10_000_000_000)
    routing_policy: RoutingPolicy | None = None
    clear_routing_policy: bool = False
    default_provider: ProviderName | None = None
    default_model: str | None = Field(default=None, max_length=200)
    clear_defaults: bool = False
    blocked_topics: list[str] | None = None
    guardrail_config: dict[str, Any] | None = None


class CreateKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="api-key", min_length=1, max_length=200)


class ProviderConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_enabled: bool = True
    base_url: str | None = Field(default=None, max_length=500)
    models: list[str] = Field(default_factory=list)
    catalog: dict[str, Any] = Field(default_factory=dict)


class CreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=200)
    role: Role = "team_user"
    team_id: uuid.UUID | None = None


@router.get("/teams")
async def list_teams(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> list[dict[str, Any]]:
    filters: list[Any] = []
    if user.role != "admin":
        if user.team_id is None:
            return []
        filters.append(teams.c.id == user.team_id)

    month = budget_month(datetime.now(UTC))
    async with _engine(request).connect() as conn:
        team_rows = (
            (
                await conn.execute(
                    sa.select(teams).where(*filters).order_by(teams.c.created_at.desc())
                )
            )
            .mappings()
            .all()
        )
        key_counts = {
            r["team_id"]: int(r["cnt"])
            for r in (
                await conn.execute(
                    sa.select(api_keys.c.team_id, sa.func.count().label("cnt"))
                    .where(api_keys.c.is_active.is_(True))
                    .group_by(api_keys.c.team_id)
                )
            )
            .mappings()
            .all()
        }
        spend_map = {
            r["team_id"]: r
            for r in (
                await conn.execute(
                    sa.select(
                        usage_attempts.c.team_id,
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                            "spent_inr"
                        ),
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.total_tokens), 0).label(
                            "spent_tokens"
                        ),
                    )
                    .where(usage_attempts.c.budget_month == month)
                    .group_by(usage_attempts.c.team_id)
                )
            )
            .mappings()
            .all()
        }

    return [
        {
            "id": str(t["id"]),
            "name": t["name"],
            "slug": t["slug"],
            "is_active": t["is_active"],
            "default_provider": t["default_provider"],
            "default_model": t["default_model"],
            "routing_policy": t["routing_policy"],
            "rpm": t["rpm"],
            "budget_inr": str(t["budget_inr"]) if t["budget_inr"] is not None else None,
            "token_budget": t["token_budget"],
            "spent_inr": str(Decimal(spend_map[t["id"]]["spent_inr"]))
            if t["id"] in spend_map
            else "0",
            "spent_tokens": int(spend_map[t["id"]]["spent_tokens"]) if t["id"] in spend_map else 0,
            "blocked_topics": t["blocked_topics"],
            "guardrail_config": t["guardrail_config"],
            "active_keys": key_counts.get(t["id"], 0),
            "created_at": t["created_at"].isoformat(),
        }
        for t in team_rows
    ]


@router.post("/teams", status_code=201)
async def create_team(
    body: CreateTeamRequest,
    request: Request,
    admin: Annotated[UserRecord, Depends(require_admin)],
) -> dict[str, Any]:
    if body.routing_policy and (body.default_provider or body.default_model):
        raise ApiError(
            400,
            "invalid_team_routing",
            "A team cannot have both routing_policy and a default provider/model.",
        )
    settings: Settings = request.app.state.settings
    pepper = require_pepper(settings)
    key, prefix = generate_key()
    key_hash = hash_key(key, pepper)
    slug = body.slug or (
        (re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:60] or "team")
        + f"-{secrets.token_hex(3)}"
    )
    team_id = uuid.uuid4()
    key_id = uuid.uuid4()
    async with _engine(request).begin() as conn:
        exists = await conn.scalar(sa.select(teams.c.id).where(teams.c.slug == slug))
        if exists is not None:
            raise ApiError(409, "team_slug_exists", "A team with this slug already exists.")
        await conn.execute(
            teams.insert().values(
                id=team_id,
                name=body.name.strip(),
                slug=slug,
                default_provider=body.default_provider,
                default_model=body.default_model,
                routing_policy=body.routing_policy,
                rpm=body.rpm,
                budget_inr=body.budget_inr,
                token_budget=body.token_budget,
                blocked_topics=body.blocked_topics,
                guardrail_config=body.guardrail_config,
            )
        )
        await conn.execute(
            api_keys.insert().values(
                id=key_id,
                team_id=team_id,
                name="default",
                key_prefix=prefix,
                key_hash=key_hash,
            )
        )
    await _user_store(request).write_audit(
        admin, "team.create", "team", str(team_id), {"slug": slug, "name": body.name}
    )
    return {
        "id": str(team_id),
        "name": body.name.strip(),
        "slug": slug,
        "api_key": key,
        "key_id": str(key_id),
        "key_prefix": prefix,
    }


@router.get("/teams/{team_id}")
async def get_team(
    team_id: uuid.UUID,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    resolve_team_scope(user, team_id)
    async with _engine(request).connect() as conn:
        t = (
            (await conn.execute(sa.select(teams).where(teams.c.id == team_id)))
            .mappings()
            .one_or_none()
        )
        if t is None:
            raise ApiError(404, "team_not_found", "Team not found.")
        keys = (
            (
                await conn.execute(
                    sa.select(
                        api_keys.c.id,
                        api_keys.c.name,
                        api_keys.c.key_prefix,
                        api_keys.c.is_active,
                        api_keys.c.created_at,
                        api_keys.c.last_used_at,
                    )
                    .where(api_keys.c.team_id == team_id)
                    .order_by(api_keys.c.created_at.desc())
                )
            )
            .mappings()
            .all()
        )
    return {
        "id": str(t["id"]),
        "name": t["name"],
        "slug": t["slug"],
        "is_active": t["is_active"],
        "default_provider": t["default_provider"],
        "default_model": t["default_model"],
        "routing_policy": t["routing_policy"],
        "rpm": t["rpm"],
        "budget_inr": str(t["budget_inr"]) if t["budget_inr"] is not None else None,
        "token_budget": t["token_budget"],
        "blocked_topics": t["blocked_topics"],
        "guardrail_config": t["guardrail_config"],
        "created_at": t["created_at"].isoformat(),
        "keys": [
            {
                "id": str(k["id"]),
                "name": k["name"],
                "key_prefix": k["key_prefix"],
                "is_active": k["is_active"],
                "created_at": k["created_at"].isoformat(),
                "last_used_at": k["last_used_at"].isoformat() if k["last_used_at"] else None,
            }
            for k in keys
        ],
    }


@router.patch("/teams/{team_id}")
async def update_team(
    team_id: uuid.UUID,
    body: UpdateTeamRequest,
    request: Request,
    admin: Annotated[UserRecord, Depends(require_admin)],
) -> dict[str, Any]:
    async with _engine(request).begin() as conn:
        current = (
            (await conn.execute(sa.select(teams).where(teams.c.id == team_id)))
            .mappings()
            .one_or_none()
        )
        if current is None:
            raise ApiError(404, "team_not_found", "Team not found.")

        updates: dict[str, Any] = {"updated_at": sa.func.now()}
        for field_name in (
            "name",
            "is_active",
            "rpm",
            "budget_inr",
            "token_budget",
            "blocked_topics",
            "guardrail_config",
        ):
            val = getattr(body, field_name)
            if val is not None:
                updates[field_name] = val

        if body.clear_routing_policy:
            updates["routing_policy"] = None
        elif body.routing_policy is not None:
            updates["routing_policy"] = body.routing_policy

        if body.clear_defaults:
            updates["default_provider"] = None
            updates["default_model"] = None
        else:
            if body.default_provider is not None:
                updates["default_provider"] = body.default_provider
            if body.default_model is not None:
                updates["default_model"] = body.default_model

        final_policy = updates.get("routing_policy", current["routing_policy"])
        final_prov = updates.get("default_provider", current["default_provider"])
        final_model = updates.get("default_model", current["default_model"])
        if final_policy is not None and (final_prov is not None or final_model is not None):
            raise ApiError(
                400,
                "invalid_team_routing",
                "A team cannot have both routing_policy and a default provider/model.",
            )

        await conn.execute(teams.update().where(teams.c.id == team_id).values(**updates))
    await _user_store(request).write_audit(
        admin, "team.update", "team", str(team_id), {"fields": sorted(updates)}
    )
    return {"id": str(team_id), "updated": True}


@router.delete("/teams/{team_id}")
async def deactivate_team(
    team_id: uuid.UUID,
    request: Request,
    admin: Annotated[UserRecord, Depends(require_admin)],
) -> dict[str, Any]:
    async with _engine(request).begin() as conn:
        res = await conn.execute(
            teams.update()
            .where(teams.c.id == team_id)
            .values(is_active=False, updated_at=sa.func.now())
        )
        if res.rowcount == 0:
            raise ApiError(404, "team_not_found", "Team not found.")
    await _user_store(request).write_audit(admin, "team.deactivate", "team", str(team_id))
    return {"id": str(team_id), "is_active": False}


@router.get("/teams/{team_id}/keys")
async def list_team_keys(
    team_id: uuid.UUID,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> list[dict[str, Any]]:
    resolve_team_scope(user, team_id)
    async with _engine(request).connect() as conn:
        keys = (
            (
                await conn.execute(
                    sa.select(api_keys)
                    .where(api_keys.c.team_id == team_id)
                    .order_by(api_keys.c.created_at.desc())
                )
            )
            .mappings()
            .all()
        )
    return [
        {
            "id": str(k["id"]),
            "name": k["name"],
            "key_prefix": k["key_prefix"],
            "is_active": k["is_active"],
            "created_at": k["created_at"].isoformat(),
            "last_used_at": k["last_used_at"].isoformat() if k["last_used_at"] else None,
        }
        for k in keys
    ]


@router.post("/teams/{team_id}/keys", status_code=201)
async def create_team_key(
    team_id: uuid.UUID,
    body: CreateKeyRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    resolve_team_scope(user, team_id)
    settings = request.app.state.settings
    await enforce_named_rate_limit(
        request,
        f"key_create:{team_id}",
        settings.max_active_keys_per_team,
        fail_policy="degraded_local",
    )
    pepper = require_pepper(settings)
    key, prefix = generate_key()
    key_id = uuid.uuid4()
    async with _engine(request).begin() as conn:
        team_row = (
            (
                await conn.execute(
                    sa.select(teams.c.id, teams.c.is_active)
                    .where(teams.c.id == team_id)
                    .with_for_update()
                )
            )
            .mappings()
            .one_or_none()
        )
        if team_row is None:
            raise ApiError(404, "team_not_found", "Team not found.")
        if not bool(team_row["is_active"]):
            raise ApiError(403, "team_inactive", "Cannot issue API keys for an inactive team.")
        active_keys = int(
            (
                await conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(api_keys)
                    .where(api_keys.c.team_id == team_id, api_keys.c.is_active.is_(True))
                )
            )
            or 0
        )
        if active_keys >= settings.max_active_keys_per_team:
            limit_n = settings.max_active_keys_per_team
            raise ApiError(
                429,
                "api_key_limit_reached",
                f"Team already has the maximum of {limit_n} active API keys.",
            )
        await conn.execute(
            api_keys.insert().values(
                id=key_id,
                team_id=team_id,
                name=body.name.strip(),
                key_prefix=prefix,
                key_hash=hash_key(key, pepper),
            )
        )
    await _user_store(request).write_audit(
        user, "api_key.create", "api_key", str(key_id), {"team_id": str(team_id), "prefix": prefix}
    )
    return {
        "id": str(key_id),
        "name": body.name.strip(),
        "key_prefix": prefix,
        "api_key": key,
    }


@router.post("/teams/{team_id}/keys/{key_id}/rotate")
async def rotate_team_key(
    team_id: uuid.UUID,
    key_id: uuid.UUID,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    resolve_team_scope(user, team_id)
    pepper = require_pepper(request.app.state.settings)
    new_key, new_prefix = generate_key()
    new_id = uuid.uuid4()
    async with _engine(request).begin() as conn:
        old = (
            (
                await conn.execute(
                    sa.select(api_keys).where(
                        api_keys.c.id == key_id, api_keys.c.team_id == team_id
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        if old is None:
            raise ApiError(404, "key_not_found", "API key not found.")
        if not old["is_active"]:
            raise ApiError(400, "key_revoked", "Cannot rotate a revoked API key.")
        await conn.execute(api_keys.update().where(api_keys.c.id == key_id).values(is_active=False))
        await conn.execute(
            api_keys.insert().values(
                id=new_id,
                team_id=team_id,
                name=f"{old['name']} (rotated)",
                key_prefix=new_prefix,
                key_hash=hash_key(new_key, pepper),
            )
        )
    await _user_store(request).write_audit(
        user,
        "api_key.rotate",
        "api_key",
        str(new_id),
        {"team_id": str(team_id), "revoked_key_id": str(key_id)},
    )
    return {
        "id": str(new_id),
        "revoked_key_id": str(key_id),
        "key_prefix": new_prefix,
        "api_key": new_key,
    }


@router.delete("/teams/{team_id}/keys/{key_id}")
async def revoke_team_key(
    team_id: uuid.UUID,
    key_id: uuid.UUID,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    resolve_team_scope(user, team_id)
    async with _engine(request).begin() as conn:
        res = await conn.execute(
            api_keys.update()
            .where(api_keys.c.id == key_id, api_keys.c.team_id == team_id)
            .values(is_active=False)
        )
        if res.rowcount == 0:
            raise ApiError(404, "key_not_found", "API key not found.")
    await _user_store(request).write_audit(
        user, "api_key.revoke", "api_key", str(key_id), {"team_id": str(team_id)}
    )
    return {"id": str(key_id), "is_active": False}


@router.get("/providers")
async def list_providers(
    request: Request,
    _: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    """Lists provider status, models, routing catalog, and pricing. Never returns API keys."""
    settings: Settings = request.app.state.settings
    registry: ProviderRegistry = request.app.state.providers
    executor = request.app.state.executor

    async with _engine(request).connect() as conn:
        overrides = {
            r["provider"]: r
            for r in (await conn.execute(sa.select(provider_configs))).mappings().all()
        }

    items: list[dict[str, Any]] = []
    for name in sorted(KNOWN_PROVIDERS):
        active_provider = registry.get(name)
        env_models_raw = str(getattr(settings, f"{name}_models", ""))
        env_models = [m.strip() for m in env_models_raw.split(",") if m.strip()]
        ov = overrides.get(name)
        breaker = executor.breakers.get(name)
        catalog = dict(ov["catalog"]) if ov and ov["catalog"] else {}
        for m, entry in settings.route_catalog.get(name, {}).items():
            catalog.setdefault(m, entry.model_dump(mode="json"))

        items.append(
            {
                "provider": name,
                "configured": getattr(settings, f"{name}_api_key", None) is not None,
                "is_enabled": bool(ov["is_enabled"])
                if ov
                else bool(getattr(settings, f"{name}_enabled", True)),
                "active_in_gateway": active_provider is not None,
                "breaker_state": breaker.state.value,
                "base_url": ov["base_url"]
                if ov and ov["base_url"]
                else getattr(settings, f"{name}_base_url", ""),
                "models": list(ov["models"])
                if ov and ov["models"]
                else (active_provider.models if active_provider else env_models),
                "catalog": catalog,
            }
        )
    return {
        "global_routing_policy": settings.routing_policy,
        "global_default_provider": settings.default_provider,
        "global_default_model": settings.default_model,
        "providers": items,
    }


@router.put("/providers/{provider}")
async def update_provider_config(
    provider: ProviderName,
    body: ProviderConfigUpdate,
    request: Request,
    admin: Annotated[UserRecord, Depends(require_admin)],
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    validated_url: str | None = None
    if body.base_url:
        try:
            validated_url = Settings.remote_providers_require_https(body.base_url)
        except ValueError as err:
            raise ApiError(400, "invalid_provider_url", str(err)) from None

    validated_catalog: dict[str, Any] = {}
    for model_id, entry_data in body.catalog.items():
        if not isinstance(entry_data, dict):
            raise ApiError(400, "invalid_catalog_entry", "Catalog entries must be objects.")
        try:
            validated_catalog[model_id] = RouteCatalogEntry.model_validate(entry_data).model_dump(
                mode="json"
            )
        except Exception as err:
            raise ApiError(400, "invalid_catalog_entry", f"Invalid catalog entry: {err}") from None

    clean_models = [m.strip() for m in body.models if m.strip()]
    async with _engine(request).begin() as conn:
        existing = await conn.scalar(
            sa.select(provider_configs.c.id).where(provider_configs.c.provider == provider)
        )
        if existing is None:
            await conn.execute(
                provider_configs.insert().values(
                    id=uuid.uuid4(),
                    provider=provider,
                    is_enabled=body.is_enabled,
                    base_url=validated_url,
                    models=clean_models,
                    catalog=validated_catalog,
                )
            )
        else:
            await conn.execute(
                provider_configs.update()
                .where(provider_configs.c.provider == provider)
                .values(
                    is_enabled=body.is_enabled,
                    base_url=validated_url,
                    models=clean_models,
                    catalog=validated_catalog,
                    updated_at=sa.func.now(),
                )
            )
    await apply_provider_overrides(
        request.app.state.providers,
        settings,
        [
            {
                "provider": provider,
                "is_enabled": body.is_enabled,
                "base_url": validated_url,
                "models": clean_models,
                "catalog": validated_catalog,
            }
        ],
    )
    await _user_store(request).write_audit(
        admin,
        "provider.update",
        "provider",
        provider,
        {"is_enabled": body.is_enabled, "models": clean_models},
    )
    return {"provider": provider, "updated": True, "reloaded": True}


@router.get("/budgets")
async def get_budgets_overview(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    scoped = resolve_team_scope(user, None)
    month = budget_month(datetime.now(UTC))
    async with _engine(request).connect() as conn:
        t_query = sa.select(teams)
        e_query = sa.select(budget_events).order_by(budget_events.c.created_at.desc()).limit(50)
        if scoped is not None:
            t_query = t_query.where(teams.c.id == scoped)
            e_query = e_query.where(budget_events.c.team_id == scoped)
        team_rows = (await conn.execute(t_query)).mappings().all()
        events = (await conn.execute(e_query)).mappings().all()
        spend_map = {
            r["team_id"]: r
            for r in (
                await conn.execute(
                    sa.select(
                        usage_attempts.c.team_id,
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.cost_inr), 0).label(
                            "spent_inr"
                        ),
                        sa.func.coalesce(sa.func.sum(usage_attempts.c.total_tokens), 0).label(
                            "spent_tokens"
                        ),
                    )
                    .where(usage_attempts.c.budget_month == month)
                    .group_by(usage_attempts.c.team_id)
                )
            )
            .mappings()
            .all()
        }
    return {
        "budget_month": month.isoformat(),
        "currency": "INR",
        "teams": [
            {
                "team_id": str(t["id"]),
                "team_name": t["name"],
                "budget_inr": str(t["budget_inr"]) if t["budget_inr"] is not None else None,
                "spent_inr": str(Decimal(spend_map[t["id"]]["spent_inr"]))
                if t["id"] in spend_map
                else "0",
                "token_budget": t["token_budget"],
                "spent_tokens": int(spend_map[t["id"]]["spent_tokens"])
                if t["id"] in spend_map
                else 0,
            }
            for t in team_rows
        ],
        "events": [
            {
                "id": str(e["id"]),
                "team_id": str(e["team_id"]),
                "event_type": e["event_type"],
                "amount_inr": str(e["amount_inr"]),
                "tokens": e["tokens"],
                "detail": e["detail"],
                "created_at": e["created_at"].isoformat(),
            }
            for e in events
        ],
    }


@router.get("/cache/stats")
async def get_cache_stats(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    cache: SemanticCache = request.app.state.cache
    scoped = resolve_team_scope(user, team_id)
    async with _engine(request).connect() as conn:
        q = sa.select(teams.c.id, teams.c.name)
        if scoped is not None:
            q = q.where(teams.c.id == scoped)
        team_rows = (await conn.execute(q)).mappings().all()

    total_entries = 0
    total_hits = 0
    per_team: list[dict[str, Any]] = []
    for t in team_rows:
        st = await cache.stats(t["id"])
        total_entries += st.entries
        total_hits += st.total_hits
        per_team.append(
            {
                "team_id": str(t["id"]),
                "team_name": t["name"],
                "entries": st.entries,
                "hits": st.total_hits,
            }
        )
    return {
        "enabled": settings.cache_enabled,
        "ttl_seconds": settings.cache_ttl_seconds,
        "similarity_threshold": settings.cache_similarity_threshold,
        "total_entries": total_entries,
        "total_hits": total_hits,
        "teams": per_team,
    }


@router.post("/cache/invalidate")
async def invalidate_cache(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
) -> dict[str, Any]:
    cache: SemanticCache = request.app.state.cache
    scoped = resolve_team_scope(user, team_id)
    deleted = 0
    if scoped is not None:
        deleted = await cache.invalidate_team(scoped)
    else:
        async with _engine(request).connect() as conn:
            tids = (await conn.execute(sa.select(teams.c.id))).scalars().all()
        for tid in tids:
            deleted += await cache.invalidate_team(tid)
    await _user_store(request).write_audit(
        user, "cache.invalidate", "cache", str(scoped or "all"), {"deleted": deleted}
    )
    return {"deleted_entries": deleted}


@router.get("/guardrails/events")
async def list_guardrail_events(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    scoped = resolve_team_scope(user, team_id)
    q = sa.select(guardrail_events).order_by(guardrail_events.c.created_at.desc()).limit(limit)
    if scoped is not None:
        q = q.where(guardrail_events.c.team_id == scoped)
    async with _engine(request).connect() as conn:
        rows = (await conn.execute(q)).mappings().all()
    return {
        "guardrails_enabled": settings.guardrails_enabled,
        "redact_pii": settings.guardrails_redact_pii,
        "events": [
            {
                "id": str(r["id"]),
                "team_id": str(r["team_id"]) if r["team_id"] else None,
                "request_id": r["request_id"],
                "event_type": r["event_type"],
                "action": r["action"],
                "summary": r["summary"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ],
    }


@router.get("/audit-logs")
async def get_audit_logs(
    request: Request,
    _: Annotated[UserRecord, Depends(require_admin)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[dict[str, Any]]:
    records = await _user_store(request).list_audits(limit)
    return [
        {
            "id": str(r.id),
            "actor_user_id": str(r.actor_user_id) if r.actor_user_id else None,
            "actor_email": r.actor_email,
            "action": r.action,
            "resource_type": r.resource_type,
            "resource_id": r.resource_id,
            "detail": r.detail,
            "created_at": r.created_at.isoformat(),
        }
        for r in records
    ]


@router.get("/users")
async def list_users(
    request: Request,
    _: Annotated[UserRecord, Depends(require_admin)],
) -> list[dict[str, Any]]:
    items = await _user_store(request).list_users()
    return [
        {
            "id": str(u.id),
            "email": u.email,
            "name": u.name,
            "role": u.role,
            "team_id": str(u.team_id) if u.team_id else None,
            "is_active": u.is_active,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
        }
        for u in items
    ]


@router.post("/users", status_code=201)
async def create_user(
    body: CreateUserRequest,
    request: Request,
    admin: Annotated[UserRecord, Depends(require_admin)],
) -> dict[str, Any]:
    store = _user_store(request)
    if await store.find_by_email(body.email) is not None:
        raise ApiError(409, "user_exists", "A user with this email already exists.")
    if body.role == "team_user" and body.team_id is None:
        raise ApiError(400, "team_required", "team_user accounts must specify a team_id.")
    user = await store.create_user(
        body.email, body.name, await hash_password_async(body.password), body.role, body.team_id
    )
    await store.write_audit(
        admin, "user.create", "user", str(user.id), {"email": user.email, "role": user.role}
    )
    return {
        "id": str(user.id),
        "email": user.email,
        "name": user.name,
        "role": user.role,
        "team_id": str(user.team_id) if user.team_id else None,
    }


@router.get("/settings")
async def get_org_settings(
    request: Request,
    _: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    return {
        "environment": settings.environment,
        "routing_policy": settings.routing_policy,
        "default_provider": settings.default_provider,
        "default_model": settings.default_model,
        "default_rpm": settings.default_rpm,
        "default_max_output_tokens": settings.default_max_output_tokens,
        "rate_limit_fail_mode": settings.rate_limit_fail_mode,
        "cache_enabled": settings.cache_enabled,
        "cache_ttl_seconds": settings.cache_ttl_seconds,
        "cache_similarity_threshold": settings.cache_similarity_threshold,
        "guardrails_enabled": settings.guardrails_enabled,
        "guardrails_redact_pii": settings.guardrails_redact_pii,
        "max_request_body_bytes": settings.max_request_body_bytes,
        "eval_hooks_enabled": settings.eval_hooks_enabled,
    }
