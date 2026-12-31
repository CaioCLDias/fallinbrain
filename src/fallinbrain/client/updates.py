"""Client updates: which release is installed, which one the server runs, and how to move.

The installed release comes from the package's PEP 610 record (``direct_url.json``), which
``uv tool install "fallinbrain @ git+<repo>@vX.Y.Z"`` writes with the requested tag. The
latest release is the one the server reports on ``/healthz``: the client follows the server
it talks to, so no other host is contacted.
"""

import base64
import enum
import importlib.metadata
import importlib.util
import json
import logging
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2

from fallinbrain.client.config import Paths

log = logging.getLogger(__name__)

PACKAGE = "fallinbrain"
CHECK_EVERY = timedelta(days=1)
CHECK_TIMEOUT_SECONDS = 2.0
HTTP_OK = 200
WAIT_FOR_EXIT_SECONDS = 120
STATE_FILE = "version-check.json"
VERSION_PATTERN = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
SAFE_URL = re.compile(r"https://[A-Za-z0-9.\-/_~]+")
EXTRA_MODULES = {"server": "fastapi", "anthropic": "anthropic"}

Version = tuple[int, int, int]


def parse_version(text: str | None) -> Version | None:
    match = VERSION_PATTERN.fullmatch((text or "").strip())
    if match is None:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def tag(version: Version) -> str:
    return "v{}.{}.{}".format(*version)


@dataclass(frozen=True)
class Installed:
    """Where this client came from: a git repository and the tag (or branch) requested."""

    url: str
    revision: str | None

    @property
    def version(self) -> Version | None:
        return parse_version(self.revision)

    @property
    def label(self) -> str:
        return self.revision or "unknown"


def installed() -> Installed | None:
    """The git install record, or ``None`` for a development checkout or another installer."""
    try:
        raw = importlib.metadata.distribution(PACKAGE).read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return None
    if not raw:
        return None
    data = json.loads(raw)
    vcs = data.get("vcs_info") if isinstance(data, dict) else None
    if not isinstance(vcs, dict) or vcs.get("vcs") != "git":
        return None
    revision = vcs.get("requested_revision")
    return Installed(str(data.get("url", "")), revision if isinstance(revision, str) else None)


def describe_installed() -> str:
    record = installed()
    return record.label if record else "development checkout"


def fetch_server_version(server: str, timeout: float = CHECK_TIMEOUT_SECONDS) -> str | None:
    """The release the server runs (its ``/healthz``), or ``None`` when it cannot be read."""
    try:
        response = httpx2.get(
            f"{server.rstrip('/')}/healthz",
            timeout=timeout,
            headers={"User-Agent": "fallinbrain-client"},
        )
    except httpx2.HTTPError:
        return None
    if response.status_code != HTTP_OK:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    version = body.get("version") if isinstance(body, dict) else None
    return version if isinstance(version, str) else None


def latest_version(
    paths: Paths,
    server: str,
    fetch: Callable[[str], str | None] = fetch_server_version,
    now: datetime | None = None,
) -> str | None:
    """The server's release, asked at most once a day per server (cached in the data dir)."""
    moment = now or datetime.now(UTC)
    state_path = paths.data_dir / STATE_FILE
    cached = _read_state(state_path)
    if cached and cached.get("server") == server:
        checked = _parse_time(cached.get("checked_at"))
        if checked and moment - checked < CHECK_EVERY:
            version = cached.get("version")
            return version if isinstance(version, str) else None
    version = fetch(server)
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    state = {"server": server, "version": version, "checked_at": moment.isoformat()}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    return version


def _read_state(path: Path) -> dict[str, object] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def newer(record: Installed | None, latest: str | None) -> Version | None:
    """The latest release when it is ahead of a tagged install; ``None`` otherwise."""
    current = record.version if record else None
    target = parse_version(latest)
    if current is None or target is None or target <= current:
        return None
    return target


def notice(record: Installed | None, latest: str | None) -> str | None:
    target = newer(record, latest)
    if target is None or record is None:
        return None
    return (
        f"fallinbrain {tag(target)} is available (installed: {record.label}). "
        "Run `fallinbrain upgrade` in a terminal."
    )


def installed_extras() -> tuple[str, ...]:
    """The extras this install carries, so an upgrade keeps them."""
    return tuple(
        extra for extra, module in EXTRA_MODULES.items() if importlib.util.find_spec(module)
    )


def install_command(record: Installed, version: Version, extras: Sequence[str]) -> list[str]:
    if SAFE_URL.fullmatch(record.url) is None:
        raise ValueError(f"unexpected install source: {record.url!r}")
    name = f"{PACKAGE}[{','.join(extras)}]" if extras else PACKAGE
    return ["uv", "tool", "install", "--force", f"{name} @ git+{record.url}@{tag(version)}"]


def display(command: Sequence[str]) -> str:
    return " ".join(f'"{part}"' if " " in part else part for part in command)


class Outcome(enum.Enum):
    DONE = "done"
    FAILED = "failed"
    STARTED = "started"
    """Handed to a separate window that waits for this process to exit (Windows)."""


def run_upgrade(command: list[str]) -> Outcome:
    """Run ``uv``. Windows cannot replace a running program, so there a new console waits
    until no fallinbrain process is left, then runs it; this process must exit meanwhile."""
    if sys.platform == "win32":
        script = windows_script(command, Path(sys.prefix))
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        subprocess.Popen(  # noqa: S603
            ["powershell", "-NoProfile", "-EncodedCommand", encoded],  # noqa: S607
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            close_fds=True,
        )
        return Outcome.STARTED
    try:
        result = subprocess.run(command, check=False)  # noqa: S603
    except FileNotFoundError:
        log.info("upgrade: uv not found")
        return Outcome.FAILED
    return Outcome.DONE if result.returncode == 0 else Outcome.FAILED


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def windows_script(command: Sequence[str], tool_env: Path) -> str:
    """PowerShell that waits for every fallinbrain process to exit, then runs ``command``.

    A process started from the tool's environment (a hook, the queue worker) holds files
    that ``uv`` must replace; running it anyway leaves the install half removed.
    """
    executable, *arguments = command
    call = "& " + " ".join(_quote(part) for part in (executable, *arguments))
    manual = _quote(display(command))
    return "\n".join(
        (
            f"$toolEnv = {_quote(str(tool_env))}",
            "Write-Host 'Waiting for fallinbrain to exit...'",
            f"for ($i = 0; $i -lt {WAIT_FOR_EXIT_SECONDS}; $i++) {{",
            "  $busy = Get-Process | Where-Object {",
            "    ($_.Path -and $_.Path.StartsWith($toolEnv, 'OrdinalIgnoreCase')) -or",
            "    $_.ProcessName -in @('fallinbrain', 'fallinbrain-admin') }",
            "  if (-not $busy) { break }",
            "  Start-Sleep -Seconds 1",
            "}",
            "if ($busy) {",
            "  Write-Host 'fallinbrain is still running (a Claude Code session or its queue).'",
            "  Write-Host 'Nothing was changed. Close it, then run:'",
            f"  Write-Host {manual}",
            "} else {",
            f"  {call}",
            "  if ($LASTEXITCODE -eq 0) { Write-Host 'fallinbrain upgraded.' }",
            f"  else {{ Write-Host 'The upgrade failed. Run it again:'; Write-Host {manual} }}",
            "}",
            "Read-Host 'Press Enter to close'",
        )
    )
