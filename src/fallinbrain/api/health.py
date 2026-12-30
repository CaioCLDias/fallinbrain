"""Liveness endpoint."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from fallinbrain import __version__

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str


@router.get("/healthz")
def healthz() -> HealthResponse:
    """Report that the process is up."""
    return HealthResponse(status="ok", version=__version__)
