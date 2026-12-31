"""On-disk job queue, so hooks return at once and nothing is lost while the server is down.

A capture hook writes one ``distill`` job per conversation chunk (already scrubbed). The
background worker distills each into candidates, drops any that still trip the scrub, and
writes one ``send`` job per memory. Send jobs wait in the queue while the server is
unreachable and go out on the next run (every hook starts the worker when work is queued).
"""

import contextlib
import json
import logging
import os
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fallinbrain.client.api import BrainClient, RejectedError, ServerUnavailableError, SourceInfo
from fallinbrain.client.candidates import candidates_from
from fallinbrain.client.config import ClientConfig, Paths
from fallinbrain.client.distill import Distiller, DistillError
from fallinbrain.client.scrub import is_clean
from fallinbrain.client.tokens import TokenStore

log = logging.getLogger(__name__)

MAX_DISTILL_ATTEMPTS = 3
JOB_TTL = timedelta(days=7)
STALE_LOCK_SECONDS = 15 * 60

ClientFactory = Callable[[str, str], BrainClient]


@dataclass
class Job:
    path: Path
    data: dict[str, Any]

    @property
    def stage(self) -> str:
        return str(self.data["stage"])

    @property
    def vault(self) -> str:
        return str(self.data["vault"])

    @property
    def git_remote(self) -> str | None:
        value = self.data.get("git_remote")
        return str(value) if value else None

    @property
    def source(self) -> SourceInfo:
        source = self.data["source"]
        return SourceInfo(source["client"], source.get("session_hash"), source.get("captured_at"))

    def expired(self, now: datetime) -> bool:
        return now - datetime.fromisoformat(self.data["created_at"]) > JOB_TTL


@dataclass
class QueueStats:
    distilled: int = 0
    sent: int = 0
    duplicates: int = 0
    rejected: int = 0
    dropped: int = 0
    waiting: int = 0
    rejections: list[str] = field(default_factory=list)


def _write_private(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.replace(temporary, path)


def enqueue(paths: Paths, data: dict[str, Any]) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    path = paths.queue_dir / f"{stamp}-{uuid.uuid4().hex[:8]}.json"
    _write_private(path, {"attempts": 0, "created_at": datetime.now(UTC).isoformat(), **data})
    return path


def pending_jobs(paths: Paths) -> list[Job]:
    if not paths.queue_dir.exists():
        return []
    jobs: list[Job] = []
    for path in sorted(paths.queue_dir.glob("*.json")):
        try:
            jobs.append(Job(path, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, json.JSONDecodeError):
            log.warning("unreadable queue file %s removed", path.name)
            path.unlink(missing_ok=True)
    return jobs


@contextlib.contextmanager
def worker_lock(paths: Paths) -> Iterator[bool]:
    """Yield ``True`` if this process may work the queue; one worker at a time."""
    lock = paths.data_dir / "worker.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    if lock.exists() and time.time() - lock.stat().st_mtime > STALE_LOCK_SECONDS:
        lock.unlink(missing_ok=True)
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        yield False
        return
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield True
    finally:
        lock.unlink(missing_ok=True)


@dataclass
class QueueWorker:
    config: ClientConfig
    paths: Paths
    tokens: TokenStore
    distiller: Distiller
    client_factory: ClientFactory = BrainClient

    def run(self) -> QueueStats:
        """Work the queue until no job is left that this run has not tried.

        Hooks that enqueue while a worker holds the lock only find it busy and exit, so the
        worker keeps draining new jobs, and checks once more after releasing the lock.
        """
        stats = QueueStats()
        seen: set[Path] = set()
        server_up = True
        while True:
            with worker_lock(self.paths) as acquired:
                if not acquired:
                    return stats
                server_up = self._drain(seen, stats, server_up)
                stats.waiting = len(pending_jobs(self.paths))
            if not any(job.path not in seen for job in pending_jobs(self.paths)):
                return stats

    def _drain(self, seen: set[Path], stats: QueueStats, server_up: bool) -> bool:
        """Try every job not yet seen, distills first, until none is new. Returns server state."""
        while True:
            fresh = [job for job in pending_jobs(self.paths) if job.path not in seen]
            if not fresh:
                return server_up
            now = datetime.now(UTC)
            for job in fresh:
                if job.expired(now):
                    seen.add(job.path)
                    stats.dropped += 1
                    job.path.unlink(missing_ok=True)
                elif job.stage == "distill":
                    seen.add(job.path)
                    self._distill(job, stats)
            for job in pending_jobs(self.paths):
                if job.stage == "send" and job.path not in seen:
                    seen.add(job.path)
                    if server_up:
                        server_up = self._send(job, stats)

    def _distill(self, job: Job, stats: QueueStats) -> None:
        try:
            candidates = self.distiller.distill(str(job.data["conversation"]))
        except DistillError as error:
            job.data["attempts"] = int(job.data["attempts"]) + 1
            log.warning("distill failed (%s), attempt %s", error, job.data["attempts"])
            if job.data["attempts"] >= MAX_DISTILL_ATTEMPTS:
                stats.dropped += 1
                job.path.unlink(missing_ok=True)
            else:
                _write_private(job.path, job.data)
            return
        clean = [c for c in candidates if is_clean(c, self.config.denylist)]
        if len(clean) < len(candidates):
            log.warning(
                "dropped %s candidate(s) that tripped the local scrub", len(candidates) - len(clean)
            )
        for candidate in clean:
            enqueue(
                self.paths,
                {
                    "stage": "send",
                    "vault": job.vault,
                    "git_remote": job.git_remote,
                    "source": job.data["source"],
                    "memory": candidate.to_json(),
                },
            )
        stats.distilled += len(clean)
        job.path.unlink(missing_ok=True)

    def _send(self, job: Job, stats: QueueStats) -> bool:
        """Send one memory. Returns ``False`` when the server is down (stop for now)."""
        server = self.config.require_server()
        token = self.tokens.get(server, job.vault)
        if token is None:
            log.warning("no token for vault %s; memory kept in the queue", job.vault)
            return True
        candidates = candidates_from([job.data["memory"]])
        if not candidates:
            job.path.unlink(missing_ok=True)
            return True
        try:
            with self.client_factory(server, token) as client:
                saved = client.save(job.vault, candidates[0], job.source, job.git_remote)
        except ServerUnavailableError as error:
            log.info("server unavailable (%s); %s kept for later", error, job.path.name)
            return False
        except RejectedError as error:
            log.warning("memory rejected by the server: %s", error.code)
            stats.rejected += 1
            stats.rejections.append(error.code)
            job.path.unlink(missing_ok=True)
            return True
        if saved.get("outcome") == "duplicate":
            stats.duplicates += 1
        else:
            stats.sent += 1
        job.path.unlink(missing_ok=True)
        return True
