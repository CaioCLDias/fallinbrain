"""Liveness and readiness endpoints."""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from fallinbrain import __version__
from fallinbrain.api.deps import RepositoriesDep
from fallinbrain.core.config import Settings

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str


def _version(request: Request) -> str:
    settings: Settings = request.app.state.settings
    return settings.version or __version__


@router.get("/healthz")
def healthz(request: Request) -> HealthResponse:
    """Report that the process is up, and which release it runs."""
    return HealthResponse(status="ok", version=_version(request))


@router.get("/readyz")
def readyz(request: Request, repos: RepositoriesDep) -> HealthResponse:
    """Report that the database answers (a failure surfaces as an error response)."""
    repos.vaults.list(frozenset())
    return HealthResponse(status="ok", version=_version(request))
