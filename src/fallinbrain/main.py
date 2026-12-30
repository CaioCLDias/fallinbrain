"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from fallinbrain import __version__
from fallinbrain.api import health, oauth, v1
from fallinbrain.api.deps import RepositoriesFactory, open_sqlalchemy_repositories
from fallinbrain.api.errors import register_error_handlers
from fallinbrain.core.config import Settings, get_settings
from fallinbrain.mcp_server.server import build_mcp_server, mcp_http_app


def create_app(
    settings: Settings | None = None, repositories: RepositoriesFactory | None = None
) -> FastAPI:
    """Build the application. Tests pass their own ``settings`` and ``repositories``."""
    settings = settings or get_settings()
    repositories = repositories or open_sqlalchemy_repositories
    mcp = build_mcp_server(repositories, settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            yield

    is_production = settings.environment == "production"
    app = FastAPI(
        title="fallinbrain",
        version=__version__,
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.repositories = repositories
    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(v1.router)
    app.include_router(oauth.router)
    # Mounted last: the MCP app serves /mcp and the OAuth protected-resource metadata.
    app.mount("/", mcp_http_app(mcp, settings))
    return app


app = create_app()
