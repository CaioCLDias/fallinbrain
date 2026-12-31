import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fallinbrain.client.api import BrainClient, ServerUnavailableError
from fallinbrain.client.candidates import Candidate
from fallinbrain.client.distill import DistillError
from fallinbrain.client.hooks import HookDeps, capture, session_hash, session_start
from fallinbrain.client.queue import (
    MAX_DISTILL_ATTEMPTS,
    STALE_LOCK_SECONDS,
    QueueWorker,
    enqueue,
    pending_jobs,
    worker_lock,
)
from fallinbrain.domain.memory import Location, MemoryStatus
from tests import fake_secrets
from tests.client.conftest import SERVER, ClientFactory, MemoryTokenStore
from tests.conftest import TokenFactory
from tests.fakes import FakeEmbedder, FakeStore

USER_TEXT = "How should search work in the brain? " * 15
ASSISTANT_TEXT = f"Use full-text search now; token {fake_secrets.GITHUB_TOKEN} is unrelated."
CONVERSATION: list[object] = [
    {"type": "user", "message": {"role": "user", "content": USER_TEXT}},
    {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": ASSISTANT_TEXT}]},
    },
]
DECISION = Candidate("decision", "Full-text search first", "Vectors arrive in phase 4.", ("db",))


class FakeDistiller:
    name = "fake"

    def __init__(self, *results: list[Candidate] | Exception) -> None:
        self.results = list(results)
        self.seen: list[str] = []

    def distill(self, conversation: str) -> list[Candidate]:
        self.seen.append(conversation)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _token(auth: TokenFactory, *scopes: str) -> str:
    return auth(*scopes)["Authorization"].removeprefix("Bearer ")


def _payload(tmp_path: Path, entries: list[object] = CONVERSATION) -> dict[str, str]:
    transcript = tmp_path / "t.jsonl"
    with transcript.open("a", encoding="utf-8") as handle:
        handle.writelines(json.dumps(entry) + "\n" for entry in entries)
    return {"session_id": "s-1", "transcript_path": str(transcript), "cwd": str(tmp_path)}


def _worker(deps: HookDeps, distiller: FakeDistiller, factory: ClientFactory) -> QueueWorker:
    return QueueWorker(deps.config, deps.paths, deps.tokens, distiller, factory)


def _add_project(store: FakeStore) -> None:
    vault = store.vaults.get_by_key("personal")
    assert vault is not None
    store.projects.add(vault.id, "brain", "Brain", ("github.com/owner/brain",))


def test_session_start_injects_the_briefing(
    deps: HookDeps,
    tokens: MemoryTokenStore,
    store: FakeStore,
    client: TestClient,
    auth: TokenFactory,
    tmp_path: Path,
) -> None:
    _add_project(store)
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:read"))
    assert session_start({"cwd": str(tmp_path)}, deps) is None  # nothing stored yet
    client.post(
        "/v1/vaults/personal/memories",
        json=DECISION.to_json() | {"project": "brain", "source": {"client": "test"}},
        headers=auth("vault:personal:write"),
    )

    output = session_start({"cwd": str(tmp_path)}, deps)

    assert output is not None
    assert output["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    context = output["hookSpecificOutput"]["additionalContext"]
    assert "vault 'personal'" in context
    assert 'project="brain"' in context
    assert "Full-text search first" in context


def test_session_start_without_token_or_when_disabled(
    deps: HookDeps, tokens: MemoryTokenStore, auth: TokenFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert session_start({}, deps) is None
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:read"))
    monkeypatch.setenv("FALLINBRAIN_HOOKS", "off")
    assert session_start({}, deps) is None


def test_capture_then_flush_saves_scrubbed_memories(
    deps: HookDeps,
    tokens: MemoryTokenStore,
    store: FakeStore,
    client_factory: ClientFactory,
    auth: TokenFactory,
    tmp_path: Path,
) -> None:
    _add_project(store)
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:write"))
    leaky = Candidate("howto", "Login", f"Use {fake_secrets.AWS_ACCESS_KEY} to log in.")
    distiller = FakeDistiller([DECISION, leaky])

    assert capture(_payload(tmp_path), deps) == 1
    stats = _worker(deps, distiller, client_factory).run()

    assert fake_secrets.GITHUB_TOKEN not in distiller.seen[0]
    assert "[REDACTED:github_token]" in distiller.seen[0]
    assert (stats.distilled, stats.sent, stats.waiting) == (1, 1, 0)
    saved = list(store.memories.rows.values())
    assert [m.content.title for m in saved if m.content] == ["Full-text search first"]
    assert saved[0].project_id is not None  # resolved from the git remote
    assert saved[0].source.client == "claude-code"
    assert saved[0].source.session_hash == session_hash("s-1")


def test_capture_only_sends_what_is_new(deps: HookDeps, tmp_path: Path) -> None:
    payload = _payload(tmp_path)
    assert capture(payload, deps) == 1
    assert capture(payload, deps) == 0  # same lines again: nothing new
    _payload(tmp_path)  # the session grew
    assert capture(payload, deps) == 1


def test_capture_skips_short_sessions_and_quiet_routes(deps: HookDeps, tmp_path: Path) -> None:
    short: list[object] = [{"type": "user", "message": {"role": "user", "content": "hi"}}]
    assert capture(_payload(tmp_path, short), deps) == 0
    assert capture({"cwd": str(tmp_path)}, deps) == 0

    deps.detect_remote = lambda _cwd: "git@github.com:acme/api.git"
    quiet = deps.config.routes[0].__class__(vault="work", remote="github.com/acme/*", capture=False)
    deps.config = deps.config.__class__(**{**deps.config.__dict__, "routes": (quiet,)})
    assert capture(_payload(tmp_path), deps) == 0
    assert pending_jobs(deps.paths) == []


def test_review_vault_rejection_and_routing(
    deps: HookDeps,
    tokens: MemoryTokenStore,
    store: FakeStore,
    client_factory: ClientFactory,
    auth: TokenFactory,
    tmp_path: Path,
) -> None:
    deps.detect_remote = lambda _cwd: "git@github.com:acme/api.git"
    tokens.set(SERVER, "work", _token(auth, "vault:work:write"))
    named = Candidate("fact", "Client", "The ACME billing service owns invoices.")
    distiller = FakeDistiller([DECISION, named])

    capture(_payload(tmp_path), deps)
    stats = _worker(deps, distiller, client_factory).run()

    assert (stats.sent, stats.rejected, stats.rejections) == (1, 1, ["denylisted_term"])
    [memory] = store.memories.rows.values()
    assert memory.status is MemoryStatus.PENDING_REVIEW


def test_send_waits_while_the_server_is_down(
    deps: HookDeps,
    tokens: MemoryTokenStore,
    store: FakeStore,
    client_factory: ClientFactory,
    auth: TokenFactory,
    tmp_path: Path,
) -> None:
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:write"))
    capture(_payload(tmp_path), deps)

    def down(server: str, token: str, **_kwargs: object) -> BrainClient:
        client = client_factory(server, token)
        client.save = lambda *_args: (_ for _ in ()).throw(ServerUnavailableError("down"))  # type: ignore[method-assign]
        return client

    first = _worker(deps, FakeDistiller([DECISION, DECISION]), down).run()
    second = _worker(deps, FakeDistiller(), client_factory).run()

    assert (first.sent, first.waiting) == (0, 2)
    assert (second.sent, second.waiting) == (2, 0)
    assert len(store.memories.rows) == 2


def test_send_keeps_memories_without_a_token(
    deps: HookDeps, client_factory: ClientFactory, tmp_path: Path
) -> None:
    capture(_payload(tmp_path), deps)
    stats = _worker(deps, FakeDistiller([DECISION]), client_factory).run()
    assert (stats.sent, stats.waiting) == (0, 1)


def test_distill_failures_retry_then_drop(
    deps: HookDeps, client_factory: ClientFactory, tmp_path: Path
) -> None:
    capture(_payload(tmp_path), deps)
    failures = [DistillError("offline")] * MAX_DISTILL_ATTEMPTS
    distiller = FakeDistiller(*failures)

    for attempt in range(1, MAX_DISTILL_ATTEMPTS + 1):
        stats = _worker(deps, distiller, client_factory).run()
        assert stats.dropped == (1 if attempt == MAX_DISTILL_ATTEMPTS else 0)
    assert pending_jobs(deps.paths) == []


def test_worker_drains_jobs_queued_while_it_runs(
    deps: HookDeps,
    tokens: MemoryTokenStore,
    store: FakeStore,
    client_factory: ClientFactory,
    auth: TokenFactory,
    tmp_path: Path,
) -> None:
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:write"))
    capture(_payload(tmp_path), deps)
    late = Candidate("fact", "Late capture", "Queued while the worker was busy.")

    class EnqueueingDistiller(FakeDistiller):
        """Simulates a hook that captures another session during the first distill."""

        def distill(self, conversation: str) -> list[Candidate]:
            if not self.seen:
                enqueue(
                    deps.paths,
                    {
                        "stage": "distill",
                        "vault": "personal",
                        "source": {"client": "claude-code"},
                        "conversation": "a later session",
                    },
                )
            return super().distill(conversation)

    stats = _worker(deps, EnqueueingDistiller([DECISION], [late]), client_factory).run()

    assert (stats.distilled, stats.sent, stats.waiting) == (2, 2, 0)
    titles = {m.content.title for m in store.memories.rows.values() if m.content}
    assert titles == {DECISION.title, late.title}


def test_expired_and_broken_jobs_are_removed(deps: HookDeps, client_factory: ClientFactory) -> None:
    enqueue(
        deps.paths,
        {
            "stage": "send",
            "vault": "personal",
            "source": {"client": "x"},
            "memory": DECISION.to_json(),
            "created_at": "2020-01-01T00:00:00+00:00",
        },
    )
    (deps.paths.queue_dir / "zz.json").write_text("{not json", encoding="utf-8")

    stats = _worker(deps, FakeDistiller(), client_factory).run()

    assert stats.dropped == 1
    assert pending_jobs(deps.paths) == []


def test_one_worker_at_a_time(deps: HookDeps) -> None:
    with worker_lock(deps.paths) as first, worker_lock(deps.paths) as second:
        assert (first, second) == (True, False)
    lock = deps.paths.data_dir / "worker.lock"
    lock.write_text("123", encoding="utf-8")
    stale = time.time() - STALE_LOCK_SECONDS - 60
    import os  # noqa: PLC0415

    os.utime(lock, (stale, stale))
    with worker_lock(deps.paths) as acquired:
        assert acquired


def test_duplicates_are_counted_not_sent_twice(
    deps: HookDeps,
    tokens: MemoryTokenStore,
    store: FakeStore,
    client_factory: ClientFactory,
    auth: TokenFactory,
    tmp_path: Path,
) -> None:
    store.embedder = FakeEmbedder()
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:write"))
    distiller = FakeDistiller([DECISION, DECISION])

    capture(_payload(tmp_path), deps)
    stats = _worker(deps, distiller, client_factory).run()

    assert (stats.sent, stats.duplicates) == (1, 1)
    assert len(store.memories.rows) == 1


def test_source_candidates_reach_the_server_with_their_location(
    deps: HookDeps,
    tokens: MemoryTokenStore,
    store: FakeStore,
    client_factory: ClientFactory,
    auth: TokenFactory,
    tmp_path: Path,
) -> None:
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:write"))
    pointer = Candidate(
        "source",
        "Order states live in the orders table",
        "Column status holds the order state.",
        location=Location("postgres", "shop.orders.status"),
    )
    leaky = Candidate(
        "source",
        "Database",
        "The main database.",
        location=Location("postgres", fake_secrets.URL_WITH_PASSWORD),
    )

    assert capture(_payload(tmp_path), deps) == 1
    stats = _worker(deps, FakeDistiller([pointer, leaky]), client_factory).run()

    assert stats.sent == 1
    [saved] = [m for m in store.memories.rows.values() if m.content]
    assert saved.content is not None
    assert saved.content.location == Location("postgres", "shop.orders.status")


def test_session_start_sends_the_role(
    deps: HookDeps,
    tokens: MemoryTokenStore,
    client: TestClient,
    auth: TokenFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:read"))
    client.post(
        "/v1/vaults/personal/memories",
        json={
            "kind": "howto",
            "title": "Dev playbook",
            "body": "Read the task card, then the linked sources, then the code.",
            "tags": ["playbook:dev"],
            "source": {"client": "test"},
        },
        headers=auth("vault:personal:write"),
    )
    monkeypatch.setenv("FALLINBRAIN_ROLE", "dev")

    output = session_start({"cwd": str(tmp_path)}, deps)

    assert output is not None
    assert "Dev playbook" in output["hookSpecificOutput"]["additionalContext"]
