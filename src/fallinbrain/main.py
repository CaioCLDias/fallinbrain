"""FastAPI application factory."""

from fastapi import FastAPI

from fallinbrain import __version__
from fallinbrain.api import health, v1
from fallinbrain.api.errors import register_error_handlers
from fallinbrain.core.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. Tests pass their own ``settings``."""
    settings = settings or get_settings()
    is_production = settings.environment == "production"
    app = FastAPI(
        title="fallinbrain",
        version=__version__,
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )
    app.state.settings = settings
    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(v1.router)
    return app


app = create_app()
