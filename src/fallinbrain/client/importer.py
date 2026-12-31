"""Import past Claude Code sessions: the retroactive version of the capture hook.

Every session takes the same path as a live one (routing, local masking, the distill queue),
so nothing reaches the server that a hook would not have sent. Planning only looks for the
working folders recorded in each transcript; nothing is queued without ``--send``.
"""

import fnmatch
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fallinbrain.client.config import ClientConfig, ConfigError, Paths
from fallinbrain.client.hooks import HookDeps, capture, seen_before
from fallinbrain.client.routing import Target, resolve

CWD_PATTERN = re.compile(r'"cwd":\s*"((?:[^"\\]|\\.)*)"')


@dataclass(frozen=True)
class SessionPlan:
    transcript: Path
    size: int
    cwd: Path | None
    target: Target | None
    skip: str | None
    seen: bool

    @property
    def project_dir(self) -> str:
        return self.transcript.parent.name

    @property
    def session_id(self) -> str:
        return self.transcript.stem


def default_projects_dir() -> Path:
    """Claude Code's transcripts folder, honouring ``CLAUDE_CONFIG_DIR`` like Claude does."""
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base).expanduser() if base else Path.home() / ".claude") / "projects"


def project_folder_name(cwd: str) -> str:
    """How Claude Code names a session's folder under projects/: the start folder with
    every character that is not a letter or digit replaced by a hyphen."""
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def session_cwd(transcript: Path) -> Path | None:
    """The folder the session belongs to.

    A session can change folders on the way, so prefer the recorded folder that matches the
    transcript's project folder name; otherwise fall back to the first one recorded.
    """
    first: str | None = None
    try:
        with transcript.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                match = CWD_PATTERN.search(line)
                if not match:
                    continue
                try:
                    cwd = json.loads(f'"{match.group(1)}"')
                except json.JSONDecodeError:
                    continue
                if not isinstance(cwd, str) or not cwd:
                    continue
                if project_folder_name(cwd) == transcript.parent.name:
                    return Path(cwd)
                first = first or cwd
    except OSError:
        return None
    return Path(first) if first else None


def transcripts(projects_dir: Path, pattern: str = "*", limit: int = 0) -> list[Path]:
    """Session transcripts, oldest first; ``limit`` keeps the most recent ones."""
    if not projects_dir.is_dir():
        return []
    found = [
        transcript
        for folder in projects_dir.iterdir()
        if folder.is_dir() and fnmatch.fnmatch(folder.name, pattern)
        for transcript in folder.glob("*.jsonl")
    ]
    found.sort(key=lambda path: path.stat().st_mtime)
    return found[-limit:] if limit > 0 else found


def plan_session(
    transcript: Path,
    config: ClientConfig,
    paths: Paths,
    detect_remote: Callable[[Path], str | None],
) -> SessionPlan:
    size = transcript.stat().st_size
    seen = seen_before(paths, transcript.stem)
    cwd = session_cwd(transcript)
    if cwd is None:
        return SessionPlan(transcript, size, None, None, "no working folder recorded", seen)
    if not cwd.is_dir():
        # Without the folder the git remote is unknown, so routing could pick the wrong vault.
        return SessionPlan(transcript, size, cwd, None, f"folder no longer exists: {cwd}", seen)
    try:
        target = resolve(config, cwd, detect_remote(cwd))
    except ConfigError as error:
        return SessionPlan(transcript, size, cwd, None, str(error), seen)
    skip = None if target.capture else "capture is off for this folder"
    return SessionPlan(transcript, size, cwd, target, skip, seen)


def import_session(plan: SessionPlan, deps: HookDeps) -> int:
    """Queue one planned session for distilling, exactly as the capture hook would."""
    if plan.skip is not None or plan.cwd is None:
        return 0
    payload = {
        "session_id": plan.session_id,
        "transcript_path": str(plan.transcript),
        "cwd": str(plan.cwd),
        "hook_event_name": "Import",
    }
    return capture(payload, deps)
