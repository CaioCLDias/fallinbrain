"""Version 1 of the REST API."""

from fastapi import APIRouter

from fallinbrain.api.v1 import context, credentials, memories, sources, vaults

router = APIRouter(prefix="/v1")
router.include_router(context.router)
router.include_router(vaults.router)
router.include_router(memories.router)
router.include_router(sources.router)
router.include_router(credentials.router)
