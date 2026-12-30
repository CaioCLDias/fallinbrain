"""Client configuration: one TOML file the user may edit by hand.

```toml
server = "https://brain.example.com"
default_vault = "personal"
vaults = ["personal", "work"]
distiller = "auto"            # auto | claude-cli | anthropic | none
denylist = ["internal-host"]   # masked locally before distilling, on top of secret rules

[[routes]]                     # first match wins; no match means default_vault
vault = "work"
remote = "github.com/acme/*"   # glob over the normalised git remote

[[routes]]
path = "~/scratch"             # this folder and everything under it
capture = false                # load context, never capture
```

Tokens never live in this file: they are kept in the OS keychain (see ``tokens``).
"""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import platformdirs
import tomli_w

APP_NAME = "fallinbrain"
HOME_ENV = "FALLINBRAIN_HOME"
DISTILLERS = ("auto", "claude-cli", "anthropic", "none")


class ConfigError(Exception):
    """The configuration file is missing a value or holds one that makes no sense."""


@dataclass(frozen=True)
class Paths:
    config_file: Path
    data_dir: Path

    @property
    def queue_dir(self) -> Path:
        return self.data_dir / "queue"

    @property
    def sessions_dir(self) -> Path:
        return self.data_dir / "sessions"

    @property
    def log_file(self) -> Path:
        return self.data_dir / "fallinbrain.log"


def default_paths() -> Paths:
    """Platform folders, or everything under ``$FALLINBRAIN_HOME`` when it is set."""
    home = os.environ.get(HOME_ENV)
    if home:
        root = Path(home).expanduser()
        return Paths(root / "config.toml", root / "data")
    return Paths(
        Path(platformdirs.user_config_dir(APP_NAME, appauthor=False)) / "config.toml",
        Path(platformdirs.user_data_dir(APP_NAME, appauthor=False)),
    )


@dataclass(frozen=True)
class Route:
    vault: str | None = None
    remote: str | None = None
    path: str | None = None
    capture: bool = True


@dataclass(frozen=True)
class ClientConfig:
    server: str | None = None
    default_vault: str | None = None
    vaults: tuple[str, ...] = ()
    distiller: str = "auto"
    denylist: tuple[str, ...] = ()
    routes: tuple[Route, ...] = field(default_factory=tuple)

    def require_server(self) -> str:
        if not self.server:
            raise ConfigError("No server configured. Run `fallinbrain login` first.")
        return self.server.rstrip("/")


def _strings(raw: dict[str, Any], key: str) -> tuple[str, ...]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"'{key}' must be a list of strings.")
    return tuple(value)


def _optional_str(raw: dict[str, Any], key: str) -> str | None:
    value = raw.get(key)
    if value is not None and not isinstance(value, str):
        raise ConfigError(f"'{key}' must be a string.")
    return value


def _route(raw: object) -> Route:
    if not isinstance(raw, dict):
        raise ConfigError("Each [[routes]] entry must be a table.")
    capture = raw.get("capture", True)
    if not isinstance(capture, bool):
        raise ConfigError("'capture' in [[routes]] must be true or false.")
    route = Route(
        vault=_optional_str(raw, "vault"),
        remote=_optional_str(raw, "remote"),
        path=_optional_str(raw, "path"),
        capture=capture,
    )
    if not route.remote and not route.path:
        raise ConfigError("Each [[routes]] entry needs 'remote' or 'path'.")
    return route


def parse_config(raw: dict[str, Any]) -> ClientConfig:
    distiller = _optional_str(raw, "distiller") or "auto"
    if distiller not in DISTILLERS:
        raise ConfigError(f"'distiller' must be one of: {', '.join(DISTILLERS)}.")
    routes = raw.get("routes", [])
    if not isinstance(routes, list):
        raise ConfigError("'routes' must be an array of tables.")
    return ClientConfig(
        server=_optional_str(raw, "server"),
        default_vault=_optional_str(raw, "default_vault"),
        vaults=_strings(raw, "vaults"),
        distiller=distiller,
        denylist=_strings(raw, "denylist"),
        routes=tuple(_route(route) for route in routes),
    )


def load_config(paths: Paths) -> ClientConfig:
    if not paths.config_file.exists():
        return ClientConfig()
    try:
        raw = tomllib.loads(paths.config_file.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{paths.config_file} is not valid TOML: {error}") from error
    return parse_config(raw)


def _route_table(route: Route) -> dict[str, Any]:
    table: dict[str, Any] = {
        key: value
        for key, value in (("vault", route.vault), ("remote", route.remote), ("path", route.path))
        if value is not None
    }
    if not route.capture:
        table["capture"] = False
    return table


def save_config(paths: Paths, config: ClientConfig) -> None:
    raw: dict[str, Any] = {
        key: value
        for key, value in (("server", config.server), ("default_vault", config.default_vault))
        if value is not None
    }
    raw["vaults"] = list(config.vaults)
    raw["distiller"] = config.distiller
    if config.denylist:
        raw["denylist"] = list(config.denylist)
    if config.routes:
        raw["routes"] = [_route_table(route) for route in config.routes]
    paths.config_file.parent.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text(tomli_w.dumps(raw), encoding="utf-8")
