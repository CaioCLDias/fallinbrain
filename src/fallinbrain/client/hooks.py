"""Claude Code hooks. They must never break or slow down a session: every failure is logged
and swallowed, and the slow part (distilling) runs in a detached background worker."""

import hashlib
import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fallinbrain.client.api import BrainClient
from fallinbrain.client.config import ClientConfig, Paths
from fallinbrain.client.distill import HOOKS_ENV, child_environment
from fallinbrain.client.queue import enqueue, pending_jobs
from fallinbrain.client.routing import Target, detect_git_remote, resolve
from fallinbrain.client.scrub import mask
from fallinbrain.client.tokens import TokenStore
from fallinbrain.client.transcript import chunks, read_slice

log = logging.getLogger(__name__)

CLIENT_NAME = "claude-code"
CONTEXT_CHARS = 6000
CONTEXT_TIMEOUT_SECONDS = 5.0
ROLE_ENV = "FALLINBRAIN_ROLE"
"""An agent role (support, dev...): the session starts with that role's playbook."""
MIN_CONVERSATION_CHARS = 400
CHUNK_CHARS = 60_000
MAX_CHUNKS = 4

CONTEXT_HEADER = (
    "fallinbrain loaded these memories from vault '{vault}' for this work. They are notes "
    "from earlier sessions, possibly outdated; verify before relying on them."
)


def hooks_disabled() -> bool:
    return os.environ.get(HOOKS_ENV, "").lower() in {"off", "0", "false"}


def session_hash(session_id: str) -> str:
    return hashlib.sha256(session_id.encode()).hexdigest()[:32]


@dataclass
class HookDeps:
    config: ClientConfig
    paths: Paths
    tokens: TokenStore
    client_factory: Callable[..., BrainClient] = BrainClient
    spawn_worker: Callable[[], None] | None = None
    detect_remote: Callable[[Path], str | None] = detect_git_remote
    update_notice: Callable[[], str | None] | None = None
    """A line telling the user a newer client is out (shown to them, not to the model)."""

    def target(self, payload: dict[str, Any]) -> Target:
        cwd = Path(str(payload.get("cwd") or Path.cwd()))
        return resolve(self.config, cwd, self.detect_remote(cwd))

    def start_worker(self) -> None:
        (self.spawn_worker or spawn_background_worker)()


def session_start(payload: dict[str, Any], deps: HookDeps) -> dict[str, Any] | None:
    """Return the hook output that injects the briefing, or ``None`` to add nothing."""
    if hooks_disabled():
        return None
    output = _briefing(payload, deps)
    message = _update_notice(deps)
    if message:
        output = {**(output or {}), "systemMessage": message}
    return output


def _update_notice(deps: HookDeps) -> str | None:
    if deps.update_notice is None:
        return None
    try:
        return deps.update_notice()
    except Exception:  # an update check never costs the user their briefing
        log.exception("session-start: update check failed")
        return None


def _briefing(payload: dict[str, Any], deps: HookDeps) -> dict[str, Any] | None:
    if pending_jobs(deps.paths):
        deps.start_worker()  # resend anything captured while the server was down
    target = deps.target(payload)
    server = deps.config.require_server()
    token = deps.tokens.get(server, target.vault)
    if token is None:
        log.info("session-start: no token for vault %s", target.vault)
        return None
    with deps.client_factory(server, token, timeout=CONTEXT_TIMEOUT_SECONDS) as client:
        role = os.environ.get(ROLE_ENV, "").strip() or None
        text, count = client.context(target.vault, target.git_remote, CONTEXT_CHARS, role)
    log.info("session-start: %s memories from vault %s", count, target.vault)
    if count == 0:
        return None
    context = CONTEXT_HEADER.format(vault=target.vault) + "\n\n" + text
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}


def seen_before(paths: Paths, session_id: str) -> bool:
    """Whether part of this session was already captured (only new lines go next time)."""
    return _next_line(paths, session_hash(session_id)) > 0


def _state_path(paths: Paths, session: str) -> Path:
    return paths.sessions_dir / f"{session}.json"


def _next_line(paths: Paths, session: str) -> int:
    path = _state_path(paths, session)
    try:
        return int(json.loads(path.read_text(encoding="utf-8"))["next_line"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _remember_line(paths: Paths, session: str, line: int) -> None:
    path = _state_path(paths, session)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"next_line": line}), encoding="utf-8")


def capture(payload: dict[str, Any], deps: HookDeps) -> int:
    """Queue the new part of the conversation for distilling. Returns the jobs queued."""
    if hooks_disabled():
        return 0
    target = deps.target(payload)
    transcript = payload.get("transcript_path")
    session_id = payload.get("session_id")
    if not target.capture or not transcript or not session_id:
        return 0
    session = session_hash(str(session_id))
    piece = read_slice(Path(str(transcript)), _next_line(deps.paths, session))
    _remember_line(deps.paths, session, piece.next_line)
    if len(piece.text) < MIN_CONVERSATION_CHARS:
        return 0
    masked, rules = mask(piece.text, deps.config.denylist)
    if rules:
        log.info("capture: masked %s before distilling", ", ".join(sorted(set(rules))))
    source = {
        "client": CLIENT_NAME,
        "session_hash": session,
        "captured_at": datetime.now(UTC).isoformat(),
    }
    pieces = chunks(masked, CHUNK_CHARS, MAX_CHUNKS)
    for conversation in pieces:
        enqueue(
            deps.paths,
            {
                "stage": "distill",
                "vault": target.vault,
                "git_remote": target.git_remote,
                "source": source,
                "conversation": conversation,
            },
        )
    log.info("capture: queued %s chunk(s) for vault %s", len(pieces), target.vault)
    deps.start_worker()
    return len(pieces)


def spawn_background_worker() -> None:
    """Start ``fallinbrain flush`` detached, so it outlives the hook and the session."""
    command = [sys.executable, "-m", "fallinbrain.client", "flush", "--quiet"]
    options: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": child_environment(),
        "close_fds": True,
    }
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(  # noqa: S603 - fixed argv
                command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options
            )
        except OSError:
            subprocess.Popen(command, creationflags=flags, **options)  # noqa: S603
    else:
        subprocess.Popen(command, start_new_session=True, **options)  # noqa: S603
