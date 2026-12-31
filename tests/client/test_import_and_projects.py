import dataclasses
import io
import json
import os
import sys
from pathlib import Path

import pytest

from fallinbrain.client import cli, importer
from fallinbrain.client.cli import App, main, project_key
from fallinbrain.client.config import ClientConfig, Paths, Route, save_config
from fallinbrain.client.queue import pending_jobs
from tests.client.conftest import SERVER, ClientFactory, MemoryTokenStore
from tests.conftest import TokenFactory

USER_TEXT = "How should the import route past sessions? " * 15


@pytest.fixture
def app(paths: Paths, tokens: MemoryTokenStore, client_factory: ClientFactory) -> App:
    lines: list[str] = []
    app = App(paths, tokens, client_factory, lines.append)
    app.lines = lines  # type: ignore[attr-defined]
    return app


def _run(app: App, monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    return main(list(argv), app)


def _output(app: App) -> str:
    return "\n".join(app.lines)  # type: ignore[attr-defined]


def _token(auth: TokenFactory, *scopes: str) -> str:
    return auth(*scopes)["Authorization"].removeprefix("Bearer ")


def _session(projects: Path, folder: str, session_id: str, cwd: Path | None) -> Path:
    transcript = projects / folder / f"{session_id}.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, object]] = [{"type": "summary", "summary": "no cwd here"}]
    message = {"role": "user", "content": USER_TEXT}
    entries.append({"type": "user", "message": message, **({"cwd": str(cwd)} if cwd else {})})
    transcript.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return transcript


def test_project_key_comes_from_the_repository_name() -> None:
    assert project_key("git@github.com:Owner/My_Repo.git") == "my-repo"
    assert project_key("https://github.com/owner/fallinbrain") == "fallinbrain"


def test_project_add_and_list(
    app: App,
    paths: Paths,
    config: ClientConfig,
    tokens: MemoryTokenStore,
    auth: TokenFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_config(paths, config)
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:read", "vault:personal:write"))
    remote: list[str | None] = ["git@github.com:Owner/My_Repo.git"]
    monkeypatch.setattr(cli, "detect_git_remote", lambda _cwd: remote[0])
    here = str(tmp_path)

    assert _run(app, monkeypatch, "project", "add", "--cwd", here) == 0
    assert _run(app, monkeypatch, "project", "add", "--cwd", here) == 2  # already there
    remote[0] = None
    assert _run(app, monkeypatch, "project", "add", "--cwd", here) == 1  # needs --key
    assert _run(app, monkeypatch, "project", "add", "--cwd", here, "--key", "notes") == 0
    assert _run(app, monkeypatch, "project", "list", "--cwd", here) == 0
    assert _run(app, monkeypatch, "project", "list", "--vault", "work") == 1  # no token

    output = _output(app)
    assert "Project 'my-repo' created in vault 'personal' (github.com/owner/my_repo)." in output
    assert "error: project_exists:" in output
    assert "No git remote here" in output
    assert "Project 'notes' created in vault 'personal' (no remote)." in output
    assert "2 project(s) in vault 'personal'." in output
    assert "- my-repo (my_repo): github.com/owner/my_repo" in output
    assert "No token for vault 'work'." in output


def test_import_plans_then_queues_like_the_hook(
    app: App,
    paths: Paths,
    config: ClientConfig,
    tokens: MemoryTokenStore,
    auth: TokenFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, quiet = tmp_path / "repo", tmp_path / "quiet"
    repo.mkdir()
    quiet.mkdir()
    save_config(paths, dataclasses.replace(config, routes=(Route(path=str(quiet), capture=False),)))
    tokens.set(SERVER, "personal", _token(auth, "vault:personal:write"))
    projects = tmp_path / "projects"
    _session(projects, "a-repo", "s-1", repo)
    _session(projects, "b-gone", "s-2", tmp_path / "deleted")
    _session(projects, "c-quiet", "s-3", quiet)
    _session(projects, "d-nocwd", "s-4", None)
    base = ("import", "--projects", str(projects))

    assert _run(app, monkeypatch, *base) == 0
    assert pending_jobs(paths) == []  # a dry run queues nothing
    dry = _output(app)
    assert "vault personal" in dry
    assert "skip: folder no longer exists" in dry
    assert "skip: capture is off for this folder" in dry
    assert "skip: no working folder recorded" in dry
    assert "4 session(s) in" in dry and "personal 1; skipped 3." in dry
    assert "Dry run: nothing queued." in dry

    assert _run(app, monkeypatch, *base, "--send", "--no-flush") == 0
    assert "Queued 1 chunk(s) for distilling." in _output(app)
    assert len(pending_jobs(paths)) == 1

    assert _run(app, monkeypatch, *base, "--send", "--filter", "a-*") == 0
    output = _output(app)
    assert "(seen before: only new lines)" in output
    assert "Queued 0 chunk(s) for distilling." in output
    assert output.splitlines()[-1].startswith("distilled 0, sent 0")
    assert pending_jobs(paths) == []


def test_import_reports_an_empty_folder_and_disabled_hooks(
    app: App,
    paths: Paths,
    config: ClientConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_config(paths, config)
    projects = tmp_path / "projects"
    assert _run(app, monkeypatch, "import", "--projects", str(projects)) == 1
    assert "No sessions found" in _output(app)

    _session(projects, "a-repo", "s-1", tmp_path)
    monkeypatch.setenv("FALLINBRAIN_HOOKS", "off")
    assert _run(app, monkeypatch, "import", "--projects", str(projects), "--send") == 1
    assert "FALLINBRAIN_HOOKS is off" in _output(app)
    assert pending_jobs(paths) == []


def test_transcripts_and_default_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    projects = tmp_path / "projects"
    older = _session(projects, "x", "old", tmp_path)
    newer = _session(projects, "y", "new", tmp_path)
    (projects / "x" / "subagents").mkdir()
    (projects / "x" / "subagents" / "agent.jsonl").write_text("{}\n", encoding="utf-8")
    newer.touch()
    older_time = newer.stat().st_mtime - 60

    os.utime(older, (older_time, older_time))

    assert importer.transcripts(projects) == [older, newer]
    assert importer.transcripts(projects, limit=1) == [newer]
    assert importer.transcripts(projects, pattern="x") == [older]
    assert importer.transcripts(tmp_path / "missing") == []
    assert importer.session_cwd(tmp_path / "missing.jsonl") is None

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "profile"))
    assert importer.default_projects_dir() == tmp_path / "profile" / "projects"
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert importer.default_projects_dir() == Path.home() / ".claude" / "projects"


def test_session_folder_prefers_the_project_folder(tmp_path: Path) -> None:
    repo = tmp_path / "my_repo"
    folder = tmp_path / "projects" / importer.project_folder_name(str(repo))
    folder.mkdir(parents=True)
    transcript = folder / "s.jsonl"
    entries = [{"cwd": str(tmp_path / "scratch")}, {"cwd": str(repo)}, {"cwd": "elsewhere"}]
    transcript.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    other = tmp_path / "projects" / "unrelated" / "s.jsonl"
    other.parent.mkdir()
    other.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")

    assert importer.project_folder_name("C:\\work\\a_b") == "C--work-a-b"
    assert importer.session_cwd(transcript) == repo
    assert importer.session_cwd(other) == tmp_path / "scratch"  # no match: the first one
