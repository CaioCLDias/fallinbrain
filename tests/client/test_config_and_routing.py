from pathlib import Path

import pytest

from fallinbrain.client.config import (
    ClientConfig,
    ConfigError,
    Paths,
    Route,
    load_config,
    parse_config,
    save_config,
)
from fallinbrain.client.routing import resolve


def test_config_round_trip(paths: Paths, config: ClientConfig) -> None:
    routed = ClientConfig(
        **{**config.__dict__, "routes": (*config.routes, Route(path="~/scratch", capture=False))}
    )
    save_config(paths, routed)

    assert load_config(paths) == routed


def test_missing_config_is_empty(paths: Paths) -> None:
    assert load_config(paths) == ClientConfig()


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"distiller": "gpt"}, "distiller"),
        ({"vaults": "personal"}, "vaults"),
        ({"routes": [{"vault": "work"}]}, "remote' or 'path"),
        ({"routes": [{"path": "/x", "capture": "no"}]}, "capture"),
        ({"server": 5}, "server"),
    ],
)
def test_invalid_config(raw: dict[str, object], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config(raw)


def test_invalid_toml(paths: Paths) -> None:
    paths.config_file.write_text("server = ", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_config(paths)


def test_routes_by_remote_path_and_default(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    (scratch / "deep").mkdir(parents=True)
    config = ClientConfig(
        default_vault="personal",
        routes=(
            Route(vault="work", remote="github.com/acme/*"),
            Route(path=str(scratch), capture=False),
        ),
    )

    work = resolve(config, tmp_path, "git@github.com:ACME/api.git")
    quiet = resolve(config, scratch / "deep", None)
    default = resolve(config, tmp_path, "https://github.com/me/site")

    assert (work.vault, work.capture) == ("work", True)
    assert (quiet.vault, quiet.capture) == ("personal", False)
    assert (default.vault, default.capture) == ("personal", True)


def test_route_needs_a_vault(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="default_vault"):
        resolve(ClientConfig(), tmp_path, None)
    with pytest.raises(ConfigError, match="default_vault"):
        resolve(ClientConfig(routes=(Route(path=str(tmp_path)),)), tmp_path, None)
