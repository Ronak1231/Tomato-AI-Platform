"""Competition test hooks. Mounted only when TAP_EVAL_HOOKS_ENABLED=true.

The contract requires them without authentication, so enable them only on evaluation
deployments: anyone who can reach the service can then create a team and spend tokens.
In production they also need TAP_EVAL_HOOKS_ALLOW_PRODUCTION=true, and team creation is
limited per process. That slows abuse down; it does not restrict who can call the hooks.
"""

import secrets
import time
from collections import deque
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from gateway.auth import new_team, query_database
from gateway.db import TeamStore
from gateway.errors import ApiError
from gateway.providers import ProviderRegistry

router = APIRouter(prefix="/api/eval", tags=["evaluation"])

PRODUCTION_TEAMS_PER_MINUTE = 10


def _admit_new_team(request: Request) -> None:
    state = request.app.state
    if not hasattr(state, "eval_team_times"):
        state.eval_team_times = deque()
    times: deque[float] = state.eval_team_times
    now = time.monotonic()
    while times and now - times[0] >= 60:
        times.popleft()
    if len(times) >= PRODUCTION_TEAMS_PER_MINUTE:
        raise ApiError(429, "rate_limit_exceeded", "Too many evaluation teams. Try again later.")
    times.append(now)


class EvalTeamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rpm: int | None = Field(default=None, ge=1, le=1_000_000)
    budget_inr: float | None = Field(default=None, ge=0, le=1_000_000_000)
    blocked_topics: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=100
    )


class EvalTeamResponse(BaseModel):
    api_key: str


class EvalProviders(BaseModel):
    providers: list[str]


@router.post("/team")
async def create_eval_team(
    request: Request, body: EvalTeamRequest | None = None
) -> EvalTeamResponse:
    settings = request.app.state.settings
    if settings.environment == "production":
        _admit_new_team(request)
    body = body or EvalTeamRequest()
    key, team = new_team(settings, f"eval-{secrets.token_hex(4)}")
    store: TeamStore = request.app.state.store
    await query_database(settings, store.create_team(replace(team, **body.model_dump())))
    return EvalTeamResponse(api_key=key)


@router.get("/providers")
async def eval_providers(request: Request) -> EvalProviders:
    registry: ProviderRegistry = request.app.state.providers
    return EvalProviders(providers=registry.names())
