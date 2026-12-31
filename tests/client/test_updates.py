import dataclasses
import io
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest

from fallinbrain.client import updates
from fallinbrain.client.cli import App, main
from fallinbrain.client.config import ClientConfig, Paths, save_config
from fallinbrain.client.hooks import HookDeps, session_start
from fallinbrain.client.updates import Installed, Outcome
from tests.client.conftest import SERVER, ClientFactory, MemoryTokenStore

REPO = "https://github.com/owner/fallinbrain"
NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)


def _installed(revision: str | None = "v0.1.2") -> Installed:
    return Installed(REPO, revision)


@pytest.fixture
def cli(
    paths: Paths, tokens: MemoryTokenStore, client_factory: ClientFactory, config: ClientConfig
) -> App:
    save_config(paths, config)
    lines: list[str] = []
    commands: list[list[str]] = []

    def upgrader(command: list[str]) -> Outcome:
        commands.append(command)
        return Outcome.DONE

    app_ = App(
        paths,
        tokens,
        client_factory,
        lines.append,
        installed=_installed,
        server_version=lambda _server: "0.1.3",
        upgrader=upgrader,
    )
    app_.lines = lines  # type: ignore[attr-defined]
    app_.commands = commands  # type: ignore[attr-defined]
    return app_


def _run(cli: App, monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    return main(list(argv), cli)


def _output(cli: App) -> str:
    return "\n".join(cli.lines)  # type: ignore[attr-defined]


def test_versions_compare_only_when_both_are_tags() -> None:
    assert updates.parse_version("v0.1.3") == (0, 1, 3)
    assert updates.parse_version("0.10.0") == (0, 10, 0)
    assert updates.parse_version("main") is None
    assert updates.newer(_installed(), "0.1.3") == (0, 1, 3)
    assert updates.newer(_installed(), "0.1.2") is None
    assert updates.newer(_installed(), "0.1.1") is None
    assert updates.newer(_installed("main"), "0.1.3") is None
    assert updates.newer(None, "0.1.3") is None
    assert updates.notice(_installed(), "0.1.3") == (
        "fallinbrain v0.1.3 is available (installed: v0.1.2). "
        "Run `fallinbrain upgrade` in a terminal."
    )
    assert updates.notice(_installed(), None) is None


def test_the_server_is_asked_at_most_once_a_day(paths: Paths) -> None:
    asked: list[str] = []

    def fetch(server: str) -> str | None:
        asked.append(server)
        return "0.1.3"

    assert updates.latest_version(paths, SERVER, fetch, NOW) == "0.1.3"
    assert updates.latest_version(paths, SERVER, fetch, NOW + timedelta(hours=23)) == "0.1.3"
    assert asked == [SERVER]
    updates.latest_version(paths, SERVER, fetch, NOW + timedelta(hours=25))
    updates.latest_version(paths, "https://other", fetch, NOW + timedelta(hours=25))
    assert asked == [SERVER, SERVER, "https://other"]


def test_server_version_reads_healthz(monkeypatch: pytest.MonkeyPatch) -> None:
    replies: list[httpx2.Response | Exception] = [
        httpx2.Response(200, json={"status": "ok", "version": "0.1.3"}),
        httpx2.Response(503),
        httpx2.Response(200, content=b"not json"),
        httpx2.ConnectError("down"),
    ]
    urls: list[str] = []

    def get(url: str, **_kwargs: object) -> httpx2.Response:
        urls.append(url)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr("fallinbrain.client.updates.httpx2.get", get)
    assert updates.fetch_server_version(SERVER + "/") == "0.1.3"
    assert [updates.fetch_server_version(SERVER) for _ in range(3)] == [None, None, None]
    assert urls[0] == f"{SERVER}/healthz"


def test_installed_reads_the_git_install_record(monkeypatch: pytest.MonkeyPatch) -> None:
    records = [
        {"url": REPO, "vcs_info": {"vcs": "git", "requested_revision": "v0.1.3"}},
        {"url": "file:///src/fallinbrain", "dir_info": {"editable": True}},
    ]

    class Distribution:
        def read_text(self, _name: str) -> str:
            return json.dumps(records.pop(0))

    monkeypatch.setattr(
        "fallinbrain.client.updates.importlib.metadata.distribution", lambda _n: Distribution()
    )
    assert updates.installed() == Installed(REPO, "v0.1.3")
    assert updates.installed() is None


def test_install_command_keeps_extras_and_rejects_odd_sources() -> None:
    assert updates.install_command(_installed(), (0, 1, 3), ("anthropic",)) == [
        "uv",
        "tool",
        "install",
        "--force",
        f"fallinbrain[anthropic] @ git+{REPO}@v0.1.3",
    ]
    with pytest.raises(ValueError, match="unexpected install source"):
        updates.install_command(Installed("https://x/a'; rm", "v0.1.2"), (0, 1, 3), ())


def test_windows_script_waits_for_fallinbrain_before_running_uv() -> None:
    command = updates.install_command(_installed(), (0, 1, 3), ())

    script = updates.windows_script(command, Path("C:/Users/o'neil/uv/tools/fallinbrain"))

    assert "'C:/Users/o''neil/uv/tools/fallinbrain'" in script.replace("\\", "/")
    assert "Get-Process" in script
    assert script.index("Get-Process") < script.index("& 'uv' 'tool' 'install'")
    assert f"'fallinbrain @ git+{REPO}@v0.1.3'" in script
    assert "Nothing was changed" in script


def test_upgrade_installs_the_server_release(cli: App, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updates, "installed_extras", lambda: ())

    assert _run(cli, monkeypatch, "upgrade", "--check") == 0
    assert "v0.1.3 is available (installed: v0.1.2)" in _output(cli)
    assert cli.commands == []  # type: ignore[attr-defined]

    assert _run(cli, monkeypatch, "upgrade") == 0
    assert cli.commands == [  # type: ignore[attr-defined]
        ["uv", "tool", "install", "--force", f"fallinbrain @ git+{REPO}@v0.1.3"]
    ]
    assert "Upgraded to v0.1.3" in _output(cli)


def test_upgrade_outcomes(cli: App, monkeypatch: pytest.MonkeyPatch) -> None:
    for outcome, code, text in (
        (Outcome.STARTED, 0, "A new window finishes"),
        (Outcome.FAILED, 1, "The upgrade failed. Run it yourself: uv tool install"),
    ):
        cli.upgrader = lambda _command, result=outcome: result  # type: ignore[misc]
        assert _run(cli, monkeypatch, "upgrade") == code
        assert text in _output(cli)


def test_upgrade_when_there_is_nothing_to_do(cli: App, monkeypatch: pytest.MonkeyPatch) -> None:
    cli.server_version = lambda _server: "0.1.2"
    assert _run(cli, monkeypatch, "upgrade") == 0
    assert "Up to date: v0.1.2." in _output(cli)

    cli.server_version = lambda _server: "0.1.1"
    assert _run(cli, monkeypatch, "upgrade") == 0
    assert "older than this client" in _output(cli)

    assert _run(cli, monkeypatch, "upgrade", "--version", "0.1.1") == 0
    assert cli.commands[-1][-1].endswith("@v0.1.1")  # type: ignore[attr-defined]

    cli.server_version = lambda _server: None
    assert _run(cli, monkeypatch, "upgrade") == 1
    assert "Pass --version X.Y.Z" in _output(cli)

    cli.installed = lambda: None
    assert _run(cli, monkeypatch, "upgrade") == 1
    assert "not installed from a git tag" in _output(cli)


def test_status_shows_the_client_release(cli: App, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(cli, monkeypatch, "status") == 0
    assert "client: v0.1.2 (v0.1.3 available: run fallinbrain upgrade)" in _output(cli)


def test_session_start_tells_the_user_about_a_new_release(deps: HookDeps) -> None:
    notified = dataclasses.replace(deps, update_notice=lambda: "fallinbrain v0.1.3 is out")
    assert session_start({}, notified) == {"systemMessage": "fallinbrain v0.1.3 is out"}

    def broken() -> str | None:
        raise RuntimeError("offline")

    assert session_start({}, dataclasses.replace(deps, update_notice=broken)) is None


def test_hook_output_carries_the_notice(cli: App, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": "."})))
    assert main(["hook", "session-start"], cli) == 0
    output = json.loads(cli.lines[-1])  # type: ignore[attr-defined]
    assert output["systemMessage"].startswith("fallinbrain v0.1.3 is available")
