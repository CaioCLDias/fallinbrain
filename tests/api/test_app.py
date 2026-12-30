import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from fallinbrain import __version__
from fallinbrain.core.config import Settings
from fallinbrain.core.errors import NotFoundError
from fallinbrain.main import create_app


def test_healthz_reports_ok() -> None:
    client = TestClient(create_app(Settings(environment="test")))

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_domain_error_is_rendered_with_its_stable_code() -> None:
    app = create_app(Settings(environment="test"))
    router = APIRouter()

    @router.get("/boom")
    def boom() -> None:
        raise NotFoundError("memory 42 not found")

    app.include_router(router)
    # Routes added after create_app land behind the catch-all MCP mount; move them first.
    app.router.routes.insert(0, app.router.routes.pop())

    response = TestClient(app).get("/boom")

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "not_found", "message": "memory 42 not found"}}


def test_docs_are_hidden_in_production() -> None:
    client = TestClient(create_app(Settings(environment="production")))

    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_settings_come_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FALLINBRAIN_ENVIRONMENT", "production")

    assert Settings().environment == "production"
