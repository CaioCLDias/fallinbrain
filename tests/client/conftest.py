from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fallinbrain.client.api import BrainClient
from fallinbrain.client.config import ClientConfig, Paths, Route
from fallinbrain.client.hooks import HookDeps

SERVER = "https://testserver"
REMOTE = "git@github.com:Owner/Brain.git"

ClientFactory = Callable[..., BrainClient]


class MemoryTokenStore:
    def __init__(self) -> None:
        self.tokens: dict[tuple[str, str], str] = {}

    def get(self, server: str, vault: str) -> str | None:
        return self.tokens.get((server, vault))

    def set(self, server: str, vault: str, token: str) -> None:
        self.tokens[(server, vault)] = token

    def delete(self, server: str, vault: str) -> None:
        self.tokens.pop((server, vault), None)


@pytest.fixture(autouse=True)
def _hooks_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FALLINBRAIN_HOOKS", raising=False)


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return Paths(tmp_path / "config.toml", tmp_path / "data")


@pytest.fixture
def tokens() -> MemoryTokenStore:
    return MemoryTokenStore()


@pytest.fixture
def client_factory(client: TestClient) -> ClientFactory:
    """BrainClients that talk to the in-process app instead of the network."""

    def make(server: str, token: str, **kwargs: Any) -> BrainClient:
        return BrainClient(server, token, transport=client._transport, **kwargs)

    return make


@pytest.fixture
def config() -> ClientConfig:
    return ClientConfig(
        server=SERVER,
        default_vault="personal",
        vaults=("personal", "work"),
        distiller="none",
        denylist=("project-falcon",),
        routes=(Route(vault="work", remote="github.com/acme/*"),),
    )


@pytest.fixture
def deps(
    config: ClientConfig, paths: Paths, tokens: MemoryTokenStore, client_factory: ClientFactory
) -> HookDeps:
    spawned: list[bool] = []
    return HookDeps(
        config,
        paths,
        tokens,
        client_factory,
        spawn_worker=lambda: spawned.append(True),
        detect_remote=lambda _cwd: REMOTE,
    )
