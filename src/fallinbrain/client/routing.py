"""Which vault a working folder belongs to, and whether its sessions may be captured."""

import fnmatch
import subprocess
from dataclasses import dataclass
from pathlib import Path

from fallinbrain.client.config import ClientConfig, ConfigError, Route
from fallinbrain.domain.memory import normalise_git_remote

GIT_TIMEOUT_SECONDS = 3


@dataclass(frozen=True)
class Target:
    vault: str
    git_remote: str | None
    capture: bool


def detect_git_remote(cwd: Path) -> str | None:
    """The ``origin`` remote of the repository holding ``cwd``, if there is one."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(cwd), "config", "--get", "remote.origin.url"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    remote = result.stdout.strip()
    return remote if result.returncode == 0 and remote else None


def _inside(cwd: Path, folder: str) -> bool:
    root = Path(folder).expanduser().resolve()
    return cwd == root or root in cwd.parents


def _matches(route: Route, cwd: Path, remote: str | None) -> bool:
    if route.path and not _inside(cwd, route.path):
        return False
    if route.remote:
        return remote is not None and fnmatch.fnmatchcase(remote, route.remote.lower())
    return True


def resolve(config: ClientConfig, cwd: Path, git_remote: str | None) -> Target:
    """First matching route wins; otherwise the default vault, with capture on."""
    remote = normalise_git_remote(git_remote) if git_remote else None
    folder = cwd.expanduser().resolve()
    for route in config.routes:
        if _matches(route, folder, remote):
            vault = route.vault or config.default_vault
            if not vault:
                raise ConfigError("A route without 'vault' needs 'default_vault' to be set.")
            return Target(vault, git_remote, route.capture)
    if not config.default_vault:
        raise ConfigError("No vault for this folder: set 'default_vault' or add a route.")
    return Target(config.default_vault, git_remote, capture=True)
