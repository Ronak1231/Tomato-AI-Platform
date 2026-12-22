"""Liveness, readiness and version endpoints."""

from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from gateway import __version__
from gateway.dependencies import run_checks

router = APIRouter(tags=["operations"])


class Liveness(BaseModel):
    status: Literal["ok"] = "ok"


class Readiness(BaseModel):
    status: Literal["ok", "unavailable"]
    dependencies: dict[str, Literal["ok", "unavailable"]]


class Version(BaseModel):
    name: str = "tomato-gateway"
    version: str = __version__


@router.get("/health/live")
async def live() -> Liveness:
    """The process is running. Deliberately checks no dependencies."""
    return Liveness()


@router.get("/health/ready", responses={503: {"model": Readiness}})
async def ready(request: Request, response: Response) -> Readiness:
    """The service can do useful work: every dependency answers."""
    results = await run_checks(
        request.app.state.checks, request.app.state.settings.dependency_timeout_seconds
    )
    healthy = all(results.values())
    if not healthy:
        response.status_code = 503
    return Readiness(
        status="ok" if healthy else "unavailable",
        dependencies={name: "ok" if up else "unavailable" for name, up in results.items()},
    )


@router.get("/version")
async def version() -> Version:
    return Version()
