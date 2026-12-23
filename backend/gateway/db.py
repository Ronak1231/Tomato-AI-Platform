"""Team and API key tables, and the only queries the gateway runs against them."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.routing import RoutingPolicy

metadata = sa.MetaData()

teams = sa.Table(
    "teams",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("slug", sa.String(80), nullable=False, unique=True),
    sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("default_provider", sa.String(40)),
    sa.Column("default_model", sa.String(200)),
    sa.Column("routing_policy", sa.String(16)),
    # Stored for the evaluation hook and enforced in M3 and M5.
    sa.Column("rpm", sa.Integer),
    sa.Column("budget_inr", sa.Numeric(14, 4)),
    sa.Column("token_budget", sa.BigInteger),
    sa.Column("blocked_topics", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    sa.Column("guardrail_config", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

api_keys = sa.Table(
    "api_keys",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("team_id", sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("key_prefix", sa.String(16), nullable=False, unique=True),
    sa.Column("key_hash", sa.String(64), nullable=False),
    sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("last_used_at", sa.DateTime(timezone=True)),
)


@dataclass(frozen=True)
class KeyRecord:
    key_id: uuid.UUID
    key_hash: str
    key_active: bool
    team_id: uuid.UUID
    team_active: bool
    default_provider: str | None = None
    default_model: str | None = None
    routing_policy: RoutingPolicy | None = None
    rpm: int | None = None
    budget_inr: Decimal | None = None
    token_budget: int | None = None
    blocked_topics: tuple[str, ...] = ()
    guardrail_config: dict[str, Any] = field(default_factory=dict)
    team_name: str = ""
    team_slug: str = ""


@dataclass(frozen=True)
class NewTeam:
    name: str
    slug: str
    key_prefix: str
    key_hash: str
    default_provider: str | None = None
    default_model: str | None = None
    rpm: int | None = None
    budget_inr: float | None = None
    token_budget: int | None = None
    blocked_topics: list[str] = field(default_factory=list)
    guardrail_config: dict[str, Any] = field(default_factory=dict)
    routing_policy: RoutingPolicy | None = None


class TeamStore(Protocol):
    async def find_key(self, prefix: str) -> KeyRecord | None: ...
    async def touch_key(self, key_id: uuid.UUID) -> None: ...
    async def create_team(self, team: NewTeam) -> None: ...


class SqlTeamStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def find_key(self, prefix: str) -> KeyRecord | None:
        query = (
            sa.select(
                api_keys.c.id.label("key_id"),
                api_keys.c.key_hash,
                api_keys.c.is_active.label("key_active"),
                teams.c.id.label("team_id"),
                teams.c.is_active.label("team_active"),
                teams.c.default_provider,
                teams.c.default_model,
                teams.c.routing_policy,
                teams.c.rpm,
                teams.c.budget_inr,
                teams.c.token_budget,
                teams.c.blocked_topics,
                teams.c.guardrail_config,
                teams.c.name.label("team_name"),
                teams.c.slug.label("team_slug"),
            )
            .join_from(api_keys, teams)
            .where(api_keys.c.key_prefix == prefix)
        )
        async with self.engine.connect() as connection:
            row = (await connection.execute(query)).mappings().one_or_none()
        if row is None:
            return None
        data = dict(row)
        data["blocked_topics"] = tuple(data.get("blocked_topics") or ())
        data["guardrail_config"] = dict(data.get("guardrail_config") or {})
        return KeyRecord(**data)

    async def touch_key(self, key_id: uuid.UUID) -> None:
        # At most one write a minute for each key, to keep the request path light.
        stale = datetime.now(UTC) - timedelta(minutes=1)
        statement = (
            api_keys.update()
            .where(api_keys.c.id == key_id)
            .where(sa.or_(api_keys.c.last_used_at.is_(None), api_keys.c.last_used_at < stale))
            .values(last_used_at=sa.func.now())
        )
        async with self.engine.begin() as connection:
            await connection.execute(statement)

    async def create_team(self, team: NewTeam) -> None:
        team_id = uuid.uuid4()
        async with self.engine.begin() as connection:
            await connection.execute(
                teams.insert().values(
                    id=team_id,
                    name=team.name,
                    slug=team.slug,
                    default_provider=team.default_provider,
                    default_model=team.default_model,
                    routing_policy=team.routing_policy,
                    rpm=team.rpm,
                    budget_inr=team.budget_inr,
                    token_budget=team.token_budget,
                    blocked_topics=team.blocked_topics,
                    guardrail_config=team.guardrail_config,
                )
            )
            await connection.execute(
                api_keys.insert().values(
                    id=uuid.uuid4(),
                    team_id=team_id,
                    name="default",
                    key_prefix=team.key_prefix,
                    key_hash=team.key_hash,
                )
            )

    async def set_routing_policy(self, slug: str, policy: RoutingPolicy | None) -> bool:
        """None clears it. The database refuses a policy for a team that has a default."""
        statement = (
            teams.update()
            .where(teams.c.slug == slug)
            .values(routing_policy=policy, updated_at=sa.func.now())
        )
        async with self.engine.begin() as connection:
            return (await connection.execute(statement)).rowcount == 1

    async def revoke_key(self, prefix: str) -> bool:
        statement = api_keys.update().where(api_keys.c.key_prefix == prefix).values(is_active=False)
        async with self.engine.begin() as connection:
            return (await connection.execute(statement)).rowcount == 1

    async def deactivate_team(self, slug: str) -> bool:
        statement = (
            teams.update()
            .where(teams.c.slug == slug)
            .values(is_active=False, updated_at=sa.func.now())
        )
        async with self.engine.begin() as connection:
            return (await connection.execute(statement)).rowcount == 1
