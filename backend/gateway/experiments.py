"""G3 Shadow Traffic and Bonus B: A/B Routing with Online Metrics & Auto-Promotion."""

import asyncio
import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Protocol

import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.config import KNOWN_PROVIDERS, ProviderName, Settings
from gateway.control_auth import (
    UserRecord,
    UserStore,
    require_user,
    resolve_team_scope,
)
from gateway.db import metadata, teams
from gateway.errors import ApiError
from gateway.guardrails import redact_pii
from gateway.providers import ProviderRegistry
from gateway.usage import price_for, read_usage

ab_experiments = sa.Table(
    "ab_experiments",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("name", sa.String(160), nullable=False),
    sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=True),
    sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("variant_a_provider", sa.String(40), nullable=False),
    sa.Column("variant_a_model", sa.String(200), nullable=False),
    sa.Column("variant_b_provider", sa.String(40), nullable=False),
    sa.Column("variant_b_model", sa.String(200), nullable=False),
    sa.Column("traffic_b_pct", sa.Integer, nullable=False),
    sa.Column("winner_variant", sa.String(8), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
)

ab_observations = sa.Table(
    "ab_observations",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column(
        "experiment_id",
        sa.Uuid,
        sa.ForeignKey("ab_experiments.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("team_id", sa.Uuid, nullable=False),
    sa.Column("request_id", sa.String(128), nullable=False),
    sa.Column("variant", sa.String(8), nullable=False),
    sa.Column("provider", sa.String(40), nullable=False),
    sa.Column("model", sa.String(200), nullable=False),
    sa.Column("succeeded", sa.Boolean, nullable=False),
    sa.Column("latency_ms", sa.Float, nullable=False),
    sa.Column("total_tokens", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("cost_inr", sa.Numeric(14, 8), nullable=False, server_default="0"),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

shadow_policies = sa.Table(
    "shadow_policies",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column(
        "team_id",
        sa.Uuid,
        sa.ForeignKey("teams.id", ondelete="CASCADE"),
        nullable=True,
        unique=True,
    ),
    sa.Column("is_enabled", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("sample_rate_pct", sa.Integer, nullable=False, server_default="100"),
    sa.Column("candidate_provider", sa.String(40), nullable=False),
    sa.Column("candidate_model", sa.String(200), nullable=False),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

shadow_results = sa.Table(
    "shadow_results",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("team_id", sa.Uuid, nullable=False),
    sa.Column("request_id", sa.String(128), nullable=False),
    sa.Column("primary_provider", sa.String(40), nullable=False),
    sa.Column("primary_model", sa.String(200), nullable=False),
    sa.Column("primary_latency_ms", sa.Float, nullable=False),
    sa.Column("primary_cost_inr", sa.Numeric(14, 8), nullable=False, server_default="0"),
    sa.Column("primary_preview", sa.Text, nullable=False, server_default=""),
    sa.Column("candidate_provider", sa.String(40), nullable=False),
    sa.Column("candidate_model", sa.String(200), nullable=False),
    sa.Column("candidate_latency_ms", sa.Float, nullable=False),
    sa.Column("candidate_cost_inr", sa.Numeric(14, 8), nullable=False, server_default="0"),
    sa.Column("candidate_status", sa.String(32), nullable=False),
    sa.Column("candidate_preview", sa.Text, nullable=False, server_default=""),
    sa.Column("similarity_score", sa.Float, nullable=False, server_default="0"),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

router = APIRouter(prefix="/admin/v1", tags=["experiments-and-shadow"])


@dataclass(frozen=True)
class AbExperiment:
    id: uuid.UUID
    name: str
    team_id: uuid.UUID | None
    is_active: bool
    variant_a_provider: str
    variant_a_model: str
    variant_b_provider: str
    variant_b_model: str
    traffic_b_pct: int
    winner_variant: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    stopped_at: datetime | None = None


@dataclass(frozen=True)
class AbAssignment:
    experiment: AbExperiment
    variant: Literal["A", "B"]
    provider: str
    model: str


@dataclass(frozen=True)
class AbObservation:
    experiment_id: uuid.UUID
    team_id: uuid.UUID
    request_id: str
    variant: Literal["A", "B"]
    provider: str
    model: str
    succeeded: bool
    latency_ms: float
    total_tokens: int
    cost_inr: Decimal


@dataclass(frozen=True)
class ShadowPolicy:
    id: uuid.UUID
    team_id: uuid.UUID | None
    is_enabled: bool
    sample_rate_pct: int
    candidate_provider: str
    candidate_model: str
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class ShadowComparison:
    team_id: uuid.UUID
    request_id: str
    primary_provider: str
    primary_model: str
    primary_latency_ms: float
    primary_cost_inr: Decimal
    primary_preview: str
    candidate_provider: str
    candidate_model: str
    candidate_latency_ms: float
    candidate_cost_inr: Decimal
    candidate_status: str
    candidate_preview: str
    similarity_score: float
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class ExperimentStore(Protocol):
    async def active_experiment_for_team(self, team_id: uuid.UUID) -> AbExperiment | None: ...
    async def list_experiments(self, team_id: uuid.UUID | None) -> list[AbExperiment]: ...
    async def get_experiment(self, exp_id: uuid.UUID) -> AbExperiment | None: ...
    async def create_experiment(
        self,
        *,
        name: str,
        team_id: uuid.UUID | None,
        variant_a_provider: str,
        variant_a_model: str,
        variant_b_provider: str,
        variant_b_model: str,
        traffic_b_pct: int,
    ) -> AbExperiment: ...
    async def stop_experiment(
        self, exp_id: uuid.UUID, winner_variant: str | None = None
    ) -> AbExperiment | None: ...
    async def promote_experiment(
        self, exp_id: uuid.UUID, winner: Literal["A", "B"]
    ) -> AbExperiment | None: ...
    async def record_observation(self, obs: AbObservation) -> None: ...
    async def get_metrics(self, exp_id: uuid.UUID) -> dict[str, Any]: ...
    async def active_shadow_for_team(self, team_id: uuid.UUID) -> ShadowPolicy | None: ...
    async def list_shadow_policies(self, team_id: uuid.UUID | None) -> list[ShadowPolicy]: ...
    async def upsert_shadow_policy(
        self,
        *,
        team_id: uuid.UUID | None,
        is_enabled: bool,
        sample_rate_pct: int,
        candidate_provider: str,
        candidate_model: str,
    ) -> ShadowPolicy: ...
    async def record_shadow_result(self, result: ShadowComparison) -> None: ...
    async def shadow_report(self, team_id: uuid.UUID | None, limit: int = 30) -> dict[str, Any]: ...


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * pct
    low = int(pos)
    high = min(low + 1, len(sorted_vals) - 1)
    frac = pos - low
    return sorted_vals[low] + (sorted_vals[high] - sorted_vals[low]) * frac


def _summarize_variant(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    if total == 0:
        return {
            "requests": 0,
            "succeeded": 0,
            "success_rate": 0.0,
            "error_rate": 0.0,
            "p50_latency_ms": 0.0,
            "p95_latency_ms": 0.0,
            "avg_tokens": 0.0,
            "total_cost_inr": "0.0000",
        }
    ok = sum(1 for r in rows if r["succeeded"])
    latencies = sorted(float(r["latency_ms"]) for r in rows)
    tokens = sum(int(r["total_tokens"]) for r in rows)
    cost = sum((Decimal(str(r["cost_inr"])) for r in rows), Decimal(0))
    return {
        "requests": total,
        "succeeded": ok,
        "success_rate": round(ok / total, 4),
        "error_rate": round((total - ok) / total, 4),
        "p50_latency_ms": round(_percentile(latencies, 0.5), 2),
        "p95_latency_ms": round(_percentile(latencies, 0.95), 2),
        "avg_tokens": round(tokens / total, 1),
        "total_cost_inr": f"{cost:.4f}",
    }


def _recommend_winner(a: dict[str, Any], b: dict[str, Any]) -> str | None:
    if a["requests"] < 1 or b["requests"] < 1:
        return None
    if b["success_rate"] > a["success_rate"] + 0.02:
        return "B"
    if a["success_rate"] > b["success_rate"] + 0.02:
        return "A"
    # Tied reliability: favor lower cost, then lower p95 latency.
    cost_a = Decimal(a["total_cost_inr"]) / a["requests"]
    cost_b = Decimal(b["total_cost_inr"]) / b["requests"]
    if cost_b < cost_a * Decimal("0.95"):
        return "B"
    if cost_a < cost_b * Decimal("0.95"):
        return "A"
    return "B" if b["p95_latency_ms"] < a["p95_latency_ms"] else "A"


class MemoryExperimentStore:
    def __init__(self) -> None:
        self.experiments: dict[uuid.UUID, AbExperiment] = {}
        self.observations: list[AbObservation] = []
        self.shadow_policies: dict[uuid.UUID | None, ShadowPolicy] = {}
        self.shadow_results: list[ShadowComparison] = []

    async def active_experiment_for_team(self, team_id: uuid.UUID) -> AbExperiment | None:
        team_matches = [
            e for e in self.experiments.values() if e.is_active and e.team_id == team_id
        ]
        if team_matches:
            return sorted(team_matches, key=lambda e: e.created_at, reverse=True)[0]
        global_matches = [e for e in self.experiments.values() if e.is_active and e.team_id is None]
        return (
            sorted(global_matches, key=lambda e: e.created_at, reverse=True)[0]
            if global_matches
            else None
        )

    async def list_experiments(self, team_id: uuid.UUID | None) -> list[AbExperiment]:
        items = list(self.experiments.values())
        if team_id is not None:
            items = [e for e in items if e.team_id == team_id or e.team_id is None]
        return sorted(items, key=lambda e: e.created_at, reverse=True)

    async def get_experiment(self, exp_id: uuid.UUID) -> AbExperiment | None:
        return self.experiments.get(exp_id)

    async def create_experiment(
        self,
        *,
        name: str,
        team_id: uuid.UUID | None,
        variant_a_provider: str,
        variant_a_model: str,
        variant_b_provider: str,
        variant_b_model: str,
        traffic_b_pct: int,
    ) -> AbExperiment:
        for eid, exp in list(self.experiments.items()):
            if exp.is_active and exp.team_id == team_id:
                self.experiments[eid] = AbExperiment(
                    **{**exp.__dict__, "is_active": False, "stopped_at": datetime.now(UTC)}
                )
        exp = AbExperiment(
            id=uuid.uuid4(),
            name=name,
            team_id=team_id,
            is_active=True,
            variant_a_provider=variant_a_provider,
            variant_a_model=variant_a_model,
            variant_b_provider=variant_b_provider,
            variant_b_model=variant_b_model,
            traffic_b_pct=traffic_b_pct,
        )
        self.experiments[exp.id] = exp
        return exp

    async def stop_experiment(
        self, exp_id: uuid.UUID, winner_variant: str | None = None
    ) -> AbExperiment | None:
        exp = self.experiments.get(exp_id)
        if exp is None:
            return None
        updated = AbExperiment(
            id=exp.id,
            name=exp.name,
            team_id=exp.team_id,
            is_active=False,
            variant_a_provider=exp.variant_a_provider,
            variant_a_model=exp.variant_a_model,
            variant_b_provider=exp.variant_b_provider,
            variant_b_model=exp.variant_b_model,
            traffic_b_pct=exp.traffic_b_pct,
            winner_variant=winner_variant or exp.winner_variant,
            created_at=exp.created_at,
            stopped_at=datetime.now(UTC),
        )
        self.experiments[exp_id] = updated
        return updated

    async def promote_experiment(
        self, exp_id: uuid.UUID, winner: Literal["A", "B"]
    ) -> AbExperiment | None:
        return await self.stop_experiment(exp_id, winner_variant=winner)

    async def record_observation(self, obs: AbObservation) -> None:
        self.observations.append(obs)

    async def get_metrics(self, exp_id: uuid.UUID) -> dict[str, Any]:
        rows_a = [
            o.__dict__ for o in self.observations if o.experiment_id == exp_id and o.variant == "A"
        ]
        rows_b = [
            o.__dict__ for o in self.observations if o.experiment_id == exp_id and o.variant == "B"
        ]
        a_stats = _summarize_variant(rows_a)
        b_stats = _summarize_variant(rows_b)
        return {
            "variant_a": a_stats,
            "variant_b": b_stats,
            "recommended_winner": _recommend_winner(a_stats, b_stats),
        }

    async def active_shadow_for_team(self, team_id: uuid.UUID) -> ShadowPolicy | None:
        policy = self.shadow_policies.get(team_id)
        if policy is not None and policy.is_enabled:
            return policy
        global_policy = self.shadow_policies.get(None)
        if global_policy is not None and global_policy.is_enabled:
            return global_policy
        return None

    async def list_shadow_policies(self, team_id: uuid.UUID | None) -> list[ShadowPolicy]:
        items = list(self.shadow_policies.values())
        if team_id is not None:
            items = [p for p in items if p.team_id == team_id or p.team_id is None]
        return sorted(items, key=lambda p: p.updated_at, reverse=True)

    async def upsert_shadow_policy(
        self,
        *,
        team_id: uuid.UUID | None,
        is_enabled: bool,
        sample_rate_pct: int,
        candidate_provider: str,
        candidate_model: str,
    ) -> ShadowPolicy:
        existing = self.shadow_policies.get(team_id)
        policy = ShadowPolicy(
            id=existing.id if existing else uuid.uuid4(),
            team_id=team_id,
            is_enabled=is_enabled,
            sample_rate_pct=sample_rate_pct,
            candidate_provider=candidate_provider,
            candidate_model=candidate_model,
        )
        self.shadow_policies[team_id] = policy
        return policy

    async def record_shadow_result(self, result: ShadowComparison) -> None:
        self.shadow_results.append(result)

    async def shadow_report(self, team_id: uuid.UUID | None, limit: int = 30) -> dict[str, Any]:
        rows = [r for r in self.shadow_results if team_id is None or r.team_id == team_id]
        rows = list(reversed(rows))[:limit]
        return _build_shadow_report(rows)


def _build_shadow_report(rows: list[ShadowComparison]) -> dict[str, Any]:
    total = len(rows)
    if total == 0:
        return {
            "total_runs": 0,
            "candidate_success_rate": 0.0,
            "avg_primary_latency_ms": 0.0,
            "avg_candidate_latency_ms": 0.0,
            "avg_similarity_score": 0.0,
            "total_primary_cost_inr": "0.0000",
            "total_candidate_cost_inr": "0.0000",
            "comparisons": [],
        }
    ok = sum(1 for r in rows if r.candidate_status == "succeeded")
    return {
        "total_runs": total,
        "candidate_success_rate": round(ok / total, 4),
        "avg_primary_latency_ms": round(sum(r.primary_latency_ms for r in rows) / total, 2),
        "avg_candidate_latency_ms": round(sum(r.candidate_latency_ms for r in rows) / total, 2),
        "avg_similarity_score": round(sum(r.similarity_score for r in rows) / total, 4),
        "total_primary_cost_inr": f"{sum((r.primary_cost_inr for r in rows), Decimal(0)):.4f}",
        "total_candidate_cost_inr": f"{sum((r.candidate_cost_inr for r in rows), Decimal(0)):.4f}",
        "comparisons": [
            {
                "team_id": str(r.team_id),
                "request_id": r.request_id,
                "primary_provider": r.primary_provider,
                "primary_model": r.primary_model,
                "primary_latency_ms": r.primary_latency_ms,
                "primary_cost_inr": f"{r.primary_cost_inr:.6f}",
                "primary_preview": r.primary_preview,
                "candidate_provider": r.candidate_provider,
                "candidate_model": r.candidate_model,
                "candidate_latency_ms": r.candidate_latency_ms,
                "candidate_cost_inr": f"{r.candidate_cost_inr:.6f}",
                "candidate_status": r.candidate_status,
                "candidate_preview": r.candidate_preview,
                "similarity_score": r.similarity_score,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
    }


class SqlExperimentStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self._skip_until: float = 0.0
        self._schema_ready: bool = False

    def _mark_missing_tables(self, event_name: str, error: Exception) -> None:
        self._skip_until = time.monotonic() + 60.0
        structlog.get_logger("gateway.experiments").warning(
            event_name, error_type=type(error).__name__
        )

    async def ensure_tables(self) -> None:
        if self._schema_ready:
            return
        try:
            async with self.engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: metadata.create_all(
                        sync_conn,
                        tables=[ab_experiments, ab_observations, shadow_policies, shadow_results],
                        checkfirst=True,
                    )
                )
            self._schema_ready = True
            self._skip_until = 0.0
        except Exception as error:
            structlog.get_logger("gateway.experiments").warning(
                "experiment_tables_init_failed", error_type=type(error).__name__
            )
            raise ApiError(
                503,
                "migration_required",
                "A/B & Shadow database tables are missing. Run Alembic migration 0009.",
            ) from None

    @staticmethod
    def _exp_from_row(row: Any) -> AbExperiment:
        return AbExperiment(
            id=row["id"],
            name=row["name"],
            team_id=row["team_id"],
            is_active=bool(row["is_active"]),
            variant_a_provider=row["variant_a_provider"],
            variant_a_model=row["variant_a_model"],
            variant_b_provider=row["variant_b_provider"],
            variant_b_model=row["variant_b_model"],
            traffic_b_pct=int(row["traffic_b_pct"]),
            winner_variant=row["winner_variant"],
            created_at=row["created_at"],
            stopped_at=row["stopped_at"],
        )

    @staticmethod
    def _shadow_from_row(row: Any) -> ShadowPolicy:
        return ShadowPolicy(
            id=row["id"],
            team_id=row["team_id"],
            is_enabled=bool(row["is_enabled"]),
            sample_rate_pct=int(row["sample_rate_pct"]),
            candidate_provider=row["candidate_provider"],
            candidate_model=row["candidate_model"],
            updated_at=row["updated_at"],
        )

    async def active_experiment_for_team(self, team_id: uuid.UUID) -> AbExperiment | None:
        if time.monotonic() < self._skip_until:
            return None
        q = (
            sa.select(ab_experiments)
            .where(ab_experiments.c.is_active.is_(True))
            .where(sa.or_(ab_experiments.c.team_id == team_id, ab_experiments.c.team_id.is_(None)))
            .order_by(
                sa.case((ab_experiments.c.team_id == team_id, 0), else_=1),
                ab_experiments.c.created_at.desc(),
            )
            .limit(1)
        )
        try:
            async with self.engine.connect() as conn:
                row = (await conn.execute(q)).mappings().one_or_none()
            return self._exp_from_row(row) if row else None
        except Exception as error:
            self._mark_missing_tables("experiment_lookup_skipped", error)
            return None

    async def list_experiments(self, team_id: uuid.UUID | None) -> list[AbExperiment]:
        q = sa.select(ab_experiments).order_by(ab_experiments.c.created_at.desc())
        if team_id is not None:
            q = q.where(
                sa.or_(ab_experiments.c.team_id == team_id, ab_experiments.c.team_id.is_(None))
            )
        try:
            async with self.engine.connect() as conn:
                rows = (await conn.execute(q)).mappings().all()
            return [self._exp_from_row(r) for r in rows]
        except Exception as error:
            structlog.get_logger("gateway.experiments").warning(
                "experiment_list_skipped", error_type=type(error).__name__
            )
            return []

    async def get_experiment(self, exp_id: uuid.UUID) -> AbExperiment | None:
        async with self.engine.connect() as conn:
            row = (
                (await conn.execute(sa.select(ab_experiments).where(ab_experiments.c.id == exp_id)))
                .mappings()
                .one_or_none()
            )
        return self._exp_from_row(row) if row else None

    async def create_experiment(
        self,
        *,
        name: str,
        team_id: uuid.UUID | None,
        variant_a_provider: str,
        variant_a_model: str,
        variant_b_provider: str,
        variant_b_model: str,
        traffic_b_pct: int,
    ) -> AbExperiment:
        await self.ensure_tables()
        exp_id = uuid.uuid4()
        async with self.engine.begin() as conn:
            # Deactivate prior active experiment for the same scope to keep routing unambiguous.
            scope_cond = (
                ab_experiments.c.team_id == team_id
                if team_id is not None
                else ab_experiments.c.team_id.is_(None)
            )
            await conn.execute(
                ab_experiments.update()
                .where(ab_experiments.c.is_active.is_(True))
                .where(scope_cond)
                .values(is_active=False, stopped_at=sa.func.now())
            )
            row = (
                (
                    await conn.execute(
                        ab_experiments.insert()
                        .values(
                            id=exp_id,
                            name=name,
                            team_id=team_id,
                            is_active=True,
                            variant_a_provider=variant_a_provider,
                            variant_a_model=variant_a_model,
                            variant_b_provider=variant_b_provider,
                            variant_b_model=variant_b_model,
                            traffic_b_pct=traffic_b_pct,
                        )
                        .returning(ab_experiments)
                    )
                )
                .mappings()
                .one()
            )
        return self._exp_from_row(row)

    async def stop_experiment(
        self, exp_id: uuid.UUID, winner_variant: str | None = None
    ) -> AbExperiment | None:
        values: dict[str, Any] = {"is_active": False, "stopped_at": sa.func.now()}
        if winner_variant is not None:
            values["winner_variant"] = winner_variant
        async with self.engine.begin() as conn:
            row = (
                (
                    await conn.execute(
                        ab_experiments.update()
                        .where(ab_experiments.c.id == exp_id)
                        .values(**values)
                        .returning(ab_experiments)
                    )
                )
                .mappings()
                .one_or_none()
            )
        return self._exp_from_row(row) if row else None

    async def promote_experiment(
        self, exp_id: uuid.UUID, winner: Literal["A", "B"]
    ) -> AbExperiment | None:
        async with self.engine.begin() as conn:
            row = (
                (
                    await conn.execute(
                        ab_experiments.update()
                        .where(ab_experiments.c.id == exp_id)
                        .values(is_active=False, winner_variant=winner, stopped_at=sa.func.now())
                        .returning(ab_experiments)
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            exp = self._exp_from_row(row)
            win_provider = exp.variant_a_provider if winner == "A" else exp.variant_b_provider
            win_model = exp.variant_a_model if winner == "A" else exp.variant_b_model
            if exp.team_id is not None:
                await conn.execute(
                    teams.update()
                    .where(teams.c.id == exp.team_id)
                    .values(
                        default_provider=win_provider,
                        default_model=win_model,
                        updated_at=sa.func.now(),
                    )
                )
        return exp

    async def record_observation(self, obs: AbObservation) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                ab_observations.insert().values(
                    id=uuid.uuid4(),
                    experiment_id=obs.experiment_id,
                    team_id=obs.team_id,
                    request_id=obs.request_id[:128],
                    variant=obs.variant,
                    provider=obs.provider,
                    model=obs.model,
                    succeeded=obs.succeeded,
                    latency_ms=obs.latency_ms,
                    total_tokens=obs.total_tokens,
                    cost_inr=obs.cost_inr,
                )
            )

    async def get_metrics(self, exp_id: uuid.UUID) -> dict[str, Any]:
        async with self.engine.connect() as conn:
            rows = (
                (
                    await conn.execute(
                        sa.select(ab_observations).where(ab_observations.c.experiment_id == exp_id)
                    )
                )
                .mappings()
                .all()
            )
        rows_a = [dict(r) for r in rows if r["variant"] == "A"]
        rows_b = [dict(r) for r in rows if r["variant"] == "B"]
        a_stats = _summarize_variant(rows_a)
        b_stats = _summarize_variant(rows_b)
        return {
            "variant_a": a_stats,
            "variant_b": b_stats,
            "recommended_winner": _recommend_winner(a_stats, b_stats),
        }

    async def active_shadow_for_team(self, team_id: uuid.UUID) -> ShadowPolicy | None:
        if time.monotonic() < self._skip_until:
            return None
        q = (
            sa.select(shadow_policies)
            .where(shadow_policies.c.is_enabled.is_(True))
            .where(
                sa.or_(shadow_policies.c.team_id == team_id, shadow_policies.c.team_id.is_(None))
            )
            .order_by(sa.case((shadow_policies.c.team_id == team_id, 0), else_=1))
            .limit(1)
        )
        try:
            async with self.engine.connect() as conn:
                row = (await conn.execute(q)).mappings().one_or_none()
            return self._shadow_from_row(row) if row else None
        except Exception as error:
            self._mark_missing_tables("shadow_lookup_skipped", error)
            return None

    async def list_shadow_policies(self, team_id: uuid.UUID | None) -> list[ShadowPolicy]:
        q = sa.select(shadow_policies).order_by(shadow_policies.c.updated_at.desc())
        if team_id is not None:
            q = q.where(
                sa.or_(shadow_policies.c.team_id == team_id, shadow_policies.c.team_id.is_(None))
            )
        try:
            async with self.engine.connect() as conn:
                rows = (await conn.execute(q)).mappings().all()
            return [self._shadow_from_row(r) for r in rows]
        except Exception as error:
            structlog.get_logger("gateway.shadow").warning(
                "shadow_list_skipped", error_type=type(error).__name__
            )
            return []

    async def upsert_shadow_policy(
        self,
        *,
        team_id: uuid.UUID | None,
        is_enabled: bool,
        sample_rate_pct: int,
        candidate_provider: str,
        candidate_model: str,
    ) -> ShadowPolicy:
        await self.ensure_tables()
        async with self.engine.begin() as conn:
            cond = (
                shadow_policies.c.team_id == team_id
                if team_id is not None
                else shadow_policies.c.team_id.is_(None)
            )
            existing = (
                await conn.execute(sa.select(shadow_policies.c.id).where(cond))
            ).scalar_one_or_none()
            if existing is None:
                row = (
                    (
                        await conn.execute(
                            shadow_policies.insert()
                            .values(
                                id=uuid.uuid4(),
                                team_id=team_id,
                                is_enabled=is_enabled,
                                sample_rate_pct=sample_rate_pct,
                                candidate_provider=candidate_provider,
                                candidate_model=candidate_model,
                            )
                            .returning(shadow_policies)
                        )
                    )
                    .mappings()
                    .one()
                )
            else:
                row = (
                    (
                        await conn.execute(
                            shadow_policies.update()
                            .where(shadow_policies.c.id == existing)
                            .values(
                                is_enabled=is_enabled,
                                sample_rate_pct=sample_rate_pct,
                                candidate_provider=candidate_provider,
                                candidate_model=candidate_model,
                                updated_at=sa.func.now(),
                            )
                            .returning(shadow_policies)
                        )
                    )
                    .mappings()
                    .one()
                )
        return self._shadow_from_row(row)

    async def record_shadow_result(self, result: ShadowComparison) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                shadow_results.insert().values(
                    id=uuid.uuid4(),
                    team_id=result.team_id,
                    request_id=result.request_id[:128],
                    primary_provider=result.primary_provider,
                    primary_model=result.primary_model,
                    primary_latency_ms=result.primary_latency_ms,
                    primary_cost_inr=result.primary_cost_inr,
                    primary_preview=result.primary_preview[:500],
                    candidate_provider=result.candidate_provider,
                    candidate_model=result.candidate_model,
                    candidate_latency_ms=result.candidate_latency_ms,
                    candidate_cost_inr=result.candidate_cost_inr,
                    candidate_status=result.candidate_status,
                    candidate_preview=result.candidate_preview[:500],
                    similarity_score=result.similarity_score,
                )
            )

    async def shadow_report(self, team_id: uuid.UUID | None, limit: int = 30) -> dict[str, Any]:
        q = sa.select(shadow_results).order_by(shadow_results.c.created_at.desc()).limit(limit)
        if team_id is not None:
            q = q.where(shadow_results.c.team_id == team_id)
        try:
            async with self.engine.connect() as conn:
                rows = (await conn.execute(q)).mappings().all()
        except Exception as error:
            structlog.get_logger("gateway.shadow").warning(
                "shadow_report_skipped", error_type=type(error).__name__
            )
            return _build_shadow_report([])
        items = [
            ShadowComparison(
                team_id=r["team_id"],
                request_id=r["request_id"],
                primary_provider=r["primary_provider"],
                primary_model=r["primary_model"],
                primary_latency_ms=float(r["primary_latency_ms"]),
                primary_cost_inr=Decimal(str(r["primary_cost_inr"])),
                primary_preview=str(r["primary_preview"]),
                candidate_provider=r["candidate_provider"],
                candidate_model=r["candidate_model"],
                candidate_latency_ms=float(r["candidate_latency_ms"]),
                candidate_cost_inr=Decimal(str(r["candidate_cost_inr"])),
                candidate_status=r["candidate_status"],
                candidate_preview=str(r["candidate_preview"]),
                similarity_score=float(r["similarity_score"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]
        return _build_shadow_report(items)


def pick_ab_assignment(experiment: AbExperiment, sticky_key: str | None = None) -> AbAssignment:
    """Assign traffic to Variant A or B (deterministic SHA-256 bucket when sticky_key is given)."""
    if sticky_key:
        digest = hashlib.sha256(f"{experiment.id}:{sticky_key}".encode()).digest()
        bucket = int.from_bytes(digest[:4], "big") % 100
    else:
        bucket = secrets.randbelow(100)
    if bucket < experiment.traffic_b_pct:
        return AbAssignment(
            experiment=experiment,
            variant="B",
            provider=experiment.variant_b_provider,
            model=experiment.variant_b_model,
        )
    return AbAssignment(
        experiment=experiment,
        variant="A",
        provider=experiment.variant_a_provider,
        model=experiment.variant_a_model,
    )


def _token_similarity(a_text: str, b_text: str) -> float:
    a_tokens = set(a_text.lower().split())
    b_tokens = set(b_text.lower().split())
    if not a_tokens and not b_tokens:
        return 1.0
    if not a_tokens or not b_tokens:
        return 0.0
    return round(len(a_tokens & b_tokens) / len(a_tokens | b_tokens), 4)


def _safe_preview(text: str) -> str:
    cleaned, _ = redact_pii(text.strip())
    return cleaned[:240]


async def execute_shadow_call(
    *,
    store: ExperimentStore,
    registry: ProviderRegistry,
    settings: Settings,
    policy: ShadowPolicy,
    team_id: uuid.UUID,
    request_id: str,
    primary_provider: str,
    primary_model: str,
    primary_latency_ms: float,
    primary_cost_inr: Decimal,
    primary_text: str,
    params: dict[str, Any],
) -> None:
    """Fire-and-forget candidate completion off the hot path and record comparison metrics."""
    candidate_provider = registry.get(policy.candidate_provider)
    if candidate_provider is None:
        return
    shadow_params = {**params, "model": policy.candidate_model}
    shadow_params.pop("stream", None)
    shadow_params.pop("stream_options", None)
    started = time.perf_counter()
    cand_text = ""
    cand_status = "failed"
    cand_cost = Decimal(0)
    try:
        async with asyncio.timeout(settings.provider_timeout_seconds):
            completion = await candidate_provider.complete(shadow_params, request_id)
        cand_text = (completion.choices[0].message.content or "") if completion.choices else ""
        cand_status = "succeeded"
        toks = read_usage(completion)
        if toks is not None:
            price = price_for(settings, policy.candidate_provider, policy.candidate_model)
            if price is not None:
                cand_cost = price.cost(toks.input, toks.output)
    except Exception as error:
        structlog.get_logger("gateway.shadow").warning(
            "shadow_candidate_failed",
            provider=policy.candidate_provider,
            model=policy.candidate_model,
            error_type=type(error).__name__,
        )
    cand_latency = round((time.perf_counter() - started) * 1000, 2)
    comparison = ShadowComparison(
        team_id=team_id,
        request_id=request_id,
        primary_provider=primary_provider,
        primary_model=primary_model,
        primary_latency_ms=primary_latency_ms,
        primary_cost_inr=primary_cost_inr,
        primary_preview=_safe_preview(primary_text),
        candidate_provider=policy.candidate_provider,
        candidate_model=policy.candidate_model,
        candidate_latency_ms=cand_latency,
        candidate_cost_inr=cand_cost,
        candidate_status=cand_status,
        candidate_preview=_safe_preview(cand_text),
        similarity_score=_token_similarity(primary_text, cand_text)
        if cand_status == "succeeded"
        else 0.0,
    )
    try:
        await store.record_shadow_result(comparison)
    except Exception as error:
        structlog.get_logger("gateway.shadow").warning(
            "shadow_persist_failed", error_type=type(error).__name__
        )


def _store(request: Request) -> ExperimentStore:
    return request.app.state.experiment_store  # type: ignore[no-any-return]


def _user_store(request: Request) -> UserStore:
    return request.app.state.user_store  # type: ignore[no-any-return]


def _exp_dict(exp: AbExperiment, metrics: dict[str, Any] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": str(exp.id),
        "name": exp.name,
        "team_id": str(exp.team_id) if exp.team_id else None,
        "is_active": exp.is_active,
        "variant_a_provider": exp.variant_a_provider,
        "variant_a_model": exp.variant_a_model,
        "variant_b_provider": exp.variant_b_provider,
        "variant_b_model": exp.variant_b_model,
        "traffic_b_pct": exp.traffic_b_pct,
        "winner_variant": exp.winner_variant,
        "created_at": exp.created_at.isoformat(),
        "stopped_at": exp.stopped_at.isoformat() if exp.stopped_at else None,
    }
    if metrics is not None:
        data["metrics"] = metrics
    return data


def _require_experiment_access(user: UserRecord, exp: AbExperiment) -> None:
    if user.role == "admin":
        return
    if exp.team_id is None or user.team_id != exp.team_id:
        raise ApiError(403, "forbidden", "Cannot access or modify another team's experiment.")


class CreateExperimentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    team_id: uuid.UUID | None = None
    variant_a_provider: ProviderName
    variant_a_model: str = Field(min_length=1, max_length=200)
    variant_b_provider: ProviderName
    variant_b_model: str = Field(min_length=1, max_length=200)
    traffic_b_pct: int = Field(default=50, ge=0, le=100)


class StopExperimentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    winner_variant: Literal["A", "B"] | None = None


class PromoteExperimentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    winner: Literal["A", "B"]


class ShadowPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    team_id: uuid.UUID | None = None
    is_enabled: bool = True
    sample_rate_pct: int = Field(default=100, ge=0, le=100)
    candidate_provider: ProviderName
    candidate_model: str = Field(min_length=1, max_length=200)


@router.get("/experiments")
async def list_experiments(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
) -> list[dict[str, Any]]:
    scoped = resolve_team_scope(user, team_id)
    exps = await _store(request).list_experiments(scoped)
    store = _store(request)
    out: list[dict[str, Any]] = []
    for exp in exps:
        metrics = await store.get_metrics(exp.id)
        out.append(_exp_dict(exp, metrics))
    return out


@router.post("/experiments", status_code=201)
async def create_experiment(
    body: CreateExperimentRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    if body.team_id is None and user.role != "admin":
        raise ApiError(403, "forbidden", "Only admins may create global A/B experiments.")
    scoped = resolve_team_scope(user, body.team_id) if body.team_id is not None else None
    if (
        body.variant_a_provider not in KNOWN_PROVIDERS
        or body.variant_b_provider not in KNOWN_PROVIDERS
    ):
        raise ApiError(400, "invalid_provider", "Unknown provider in experiment.")
    exp = await _store(request).create_experiment(
        name=body.name.strip(),
        team_id=scoped,
        variant_a_provider=body.variant_a_provider,
        variant_a_model=body.variant_a_model.strip(),
        variant_b_provider=body.variant_b_provider,
        variant_b_model=body.variant_b_model.strip(),
        traffic_b_pct=body.traffic_b_pct,
    )
    await _user_store(request).write_audit(
        user, "experiment.create", "ab_experiment", str(exp.id), {"name": exp.name}
    )
    return _exp_dict(exp, await _store(request).get_metrics(exp.id))


@router.get("/experiments/{exp_id}/metrics")
async def experiment_metrics(
    exp_id: uuid.UUID,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    store = _store(request)
    exp = await store.get_experiment(exp_id)
    if exp is None:
        raise ApiError(404, "not_found", "Experiment not found.")
    _require_experiment_access(user, exp)
    return _exp_dict(exp, await store.get_metrics(exp_id))


@router.post("/experiments/{exp_id}/stop")
async def stop_experiment(
    exp_id: uuid.UUID,
    body: StopExperimentRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    store = _store(request)
    existing = await store.get_experiment(exp_id)
    if existing is None:
        raise ApiError(404, "not_found", "Experiment not found.")
    _require_experiment_access(user, existing)
    updated = await store.stop_experiment(exp_id, winner_variant=body.winner_variant)
    if updated is None:
        raise ApiError(404, "not_found", "Experiment not found.")
    await _user_store(request).write_audit(
        user, "experiment.stop", "ab_experiment", str(exp_id), {"winner": body.winner_variant}
    )
    return _exp_dict(updated, await store.get_metrics(exp_id))


@router.post("/experiments/{exp_id}/promote")
async def promote_experiment(
    exp_id: uuid.UUID,
    body: PromoteExperimentRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    store = _store(request)
    existing = await store.get_experiment(exp_id)
    if existing is None:
        raise ApiError(404, "not_found", "Experiment not found.")
    _require_experiment_access(user, existing)
    updated = await store.promote_experiment(exp_id, body.winner)
    if updated is None:
        raise ApiError(404, "not_found", "Experiment not found.")
    await _user_store(request).write_audit(
        user, "experiment.promote", "ab_experiment", str(exp_id), {"winner": body.winner}
    )
    return _exp_dict(updated, await store.get_metrics(exp_id))


@router.get("/shadow")
async def list_shadow_policies(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
) -> list[dict[str, Any]]:
    scoped = resolve_team_scope(user, team_id)
    policies = await _store(request).list_shadow_policies(scoped)
    return [
        {
            "id": str(p.id),
            "team_id": str(p.team_id) if p.team_id else None,
            "is_enabled": p.is_enabled,
            "sample_rate_pct": p.sample_rate_pct,
            "candidate_provider": p.candidate_provider,
            "candidate_model": p.candidate_model,
            "updated_at": p.updated_at.isoformat(),
        }
        for p in policies
    ]


@router.put("/shadow")
async def upsert_shadow_policy(
    body: ShadowPolicyRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    if body.team_id is None and user.role != "admin":
        raise ApiError(403, "forbidden", "Only admins may configure global shadow routing.")
    scoped = resolve_team_scope(user, body.team_id) if body.team_id is not None else None
    policy = await _store(request).upsert_shadow_policy(
        team_id=scoped,
        is_enabled=body.is_enabled,
        sample_rate_pct=body.sample_rate_pct,
        candidate_provider=body.candidate_provider,
        candidate_model=body.candidate_model.strip(),
    )
    await _user_store(request).write_audit(
        user,
        "shadow.upsert",
        "shadow_policy",
        str(policy.id),
        {
            "enabled": policy.is_enabled,
            "candidate_provider": policy.candidate_provider,
            "candidate_model": policy.candidate_model,
        },
    )
    return {
        "id": str(policy.id),
        "team_id": str(policy.team_id) if policy.team_id else None,
        "is_enabled": policy.is_enabled,
        "sample_rate_pct": policy.sample_rate_pct,
        "candidate_provider": policy.candidate_provider,
        "candidate_model": policy.candidate_model,
        "updated_at": policy.updated_at.isoformat(),
    }


@router.get("/shadow/report")
async def get_shadow_report(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> dict[str, Any]:
    scoped = resolve_team_scope(user, team_id)
    return await _store(request).shadow_report(scoped, limit=limit)
