import io
import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fallinbrain.client import install
from fallinbrain.client.cli import App, main
from fallinbrain.client.config import ClientConfig, Paths, load_config, save_config
from fallinbrain.domain.memory import MemoryContent, MemoryKind, MemorySource, MemoryStatus
from fallinbrain.services.ports import NewMemory
from tests.client.conftest import SERVER, ClientFactory, MemoryTokenStore
from tests.conftest import TokenFactory
from tests.fakes import FakeStore

OTHER_HOOK = {"hooks": [{"type": "command", "command": "echo hi"}]}


def test_install_is_idempotent_and_keeps_other_hooks(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"model": "opus", "hooks": {"SessionStart": [OTHER_HOOK]}}), encoding="utf-8"
    )

    install.install(settings)
    install.install(settings)
    data = json.loads(settings.read_text(encoding="utf-8"))

    assert data["model"] == "opus"
    assert data["hooks"]["SessionStart"][0] == OTHER_HOOK
    assert len(data["hooks"]["SessionStart"]) == 2
    assert set(data["hooks"]) == {"SessionStart", "PreCompact", "SessionEnd"}
    command = data["hooks"]["SessionEnd"][0]["hooks"][0]["command"]
    assert command.endswith("-m fallinbrain.client hook capture")
    assert (tmp_path / "settings.json.fallinbrain.bak").exists()

    assert install.uninstall(settings)
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "model": "opus",
        "hooks": {"SessionStart": [OTHER_HOOK]},
    }
    assert not install.uninstall(settings)


def test_install_into_a_new_file(tmp_path: Path) -> None:
    settings = tmp_path / ".claude" / "settings.json"
    install.install(settings)
    assert install.uninstall(settings)
    assert json.loads(settings.read_text(encoding="utf-8")) == {}


def test_install_refuses_a_non_object(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        install.install(settings)


@pytest.fixture
def app(paths: Paths, tokens: MemoryTokenStore, client_factory: ClientFactory) -> App:
    lines: list[str] = []
    app = App(paths, tokens, client_factory, lines.append)
    app.lines = lines  # type: ignore[attr-defined]
    return app


def _run(app: App, monkeypatch: pytest.MonkeyPatch, *argv: str, stdin: str = "") -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    return main(list(argv), app)


def test_login_status_logout(
    app: App,
    paths: Paths,
    tokens: MemoryTokenStore,
    auth: TokenFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = auth("vault:personal:read", "vault:personal:write")["Authorization"][7:]

    code = _run(
        app,
        monkeypatch,
        "login",
        "--server",
        SERVER,
        "--vault",
        "personal",
        "--token-stdin",
        stdin=token + "\n",
    )

    assert code == 0
    assert tokens.get(SERVER, "personal") == token
    assert load_config(paths) == ClientConfig(
        server=SERVER, default_vault="personal", vaults=("personal",)
    )
    assert _run(app, monkeypatch, "status", "--cwd", str(paths.data_dir.parent)) == 0
    output = "\n".join(app.lines)  # type: ignore[attr-defined]
    assert "vault personal (default): token stored" in output
    assert "queue: 0 to distill, 0 to send" in output

    assert _run(app, monkeypatch, "logout", "--vault", "personal") == 0
    assert tokens.get(SERVER, "personal") is None
    assert load_config(paths).vaults == ()


def test_login_failures(app: App, auth: TokenFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    token = auth("vault:personal:read")["Authorization"][7:]
    assert _run(app, monkeypatch, "login", "--vault", "personal", "--token-stdin", stdin=token) == 2
    assert (
        _run(
            app,
            monkeypatch,
            "login",
            "--server",
            SERVER,
            "--vault",
            "work",
            "--token-stdin",
            stdin=token,
        )
        == 1
    )
    assert (
        _run(
            app,
            monkeypatch,
            "login",
            "--server",
            SERVER,
            "--vault",
            "personal",
            "--token-stdin",
            stdin="fb_wrong",
        )
        == 1
    )


def test_context_and_flush_commands(
    app: App, paths: Paths, config: ClientConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_config(paths, config)
    assert _run(app, monkeypatch, "context", "--cwd", str(paths.data_dir.parent)) == 0
    assert _run(app, monkeypatch, "flush") == 0
    assert app.lines[-2:] == [  # type: ignore[attr-defined]
        "No memories.",
        "distilled 0, sent 0, duplicates 0, rejected 0, dropped 0, waiting 0",
    ]


def test_hook_command_never_fails(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(app, monkeypatch, "hook", "session-start", stdin="{not json") == 0
    assert _run(app, monkeypatch, "hook", "capture", stdin="{}") == 0
    assert "Traceback" in app.paths.log_file.read_text(encoding="utf-8")


def test_config_errors_are_reported(
    app: App, paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths.config_file.parent.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text('distiller = "gpt"', encoding="utf-8")
    assert _run(app, monkeypatch, "flush") == 2
    assert app.lines[-1].startswith("error:")  # type: ignore[attr-defined]


def test_hooks_install_commands(app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = str(tmp_path / "settings.json")
    assert _run(app, monkeypatch, "install-hooks", "--settings", settings) == 0
    assert _run(app, monkeypatch, "uninstall-hooks", "--settings", settings) == 0
    assert _run(app, monkeypatch, "uninstall-hooks", "--settings", settings) == 0
    assert app.lines[-1].startswith("No fallinbrain hooks")  # type: ignore[attr-defined]


def test_client_does_not_import_the_server_stack() -> None:
    code = (
        "import sys, fallinbrain.client.cli, fallinbrain.client.hooks;"
        "heavy = {'fastapi', 'sqlalchemy', 'mcp', 'starlette', 'pydantic', 'anthropic'};"
        "print(sorted(heavy & set(sys.modules)))"
    )
    result = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_hook_session_start_prints_the_hook_output(
    app: App,
    paths: Paths,
    config: ClientConfig,
    tokens: MemoryTokenStore,
    client: TestClient,
    auth: TokenFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_config(paths, config)
    tokens.set(SERVER, "personal", auth("vault:personal:read")["Authorization"][7:])
    client.post(
        "/v1/vaults/personal/memories",
        json={"kind": "fact", "title": "Known", "body": "Stored.", "source": {"client": "t"}},
        headers=auth("vault:personal:write"),
    )
    payload = json.dumps({"cwd": str(paths.data_dir.parent)})

    assert _run(app, monkeypatch, "hook", "session-start", stdin=payload) == 0
    output = json.loads(app.lines[-1])  # type: ignore[attr-defined]
    assert "Known" in output["hookSpecificOutput"]["additionalContext"]


def test_review_command_accepts_forgets_and_skips(
    app: App,
    paths: Paths,
    config: ClientConfig,
    tokens: MemoryTokenStore,
    store: FakeStore,
    auth: TokenFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_config(paths, config)
    work = store.vaults.get_by_key("work")
    assert work is not None
    for title in ("First", "Second", "Third"):
        store.memories.add(
            NewMemory(
                work.id,
                None,
                MemoryContent(MemoryKind.FACT, title, f"{title} note.", ("t",)),
                MemoryStatus.PENDING_REVIEW,
                MemorySource("test"),
            )
        )
    tokens.set(
        SERVER,
        "work",
        auth("vault:work:read", "vault:work:write", "vault:work:review")[
            "Authorization"
        ].removeprefix("Bearer "),
    )
    answers = iter(["a", "f", "s"])
    app.ask = lambda _prompt: next(answers)

    assert _run(app, monkeypatch, "review", "--vault", "work", "--list") == 0
    assert app.lines[0] == "3 memories waiting for review in 'work'."  # type: ignore[attr-defined]
    assert all(m.status is MemoryStatus.PENDING_REVIEW for m in store.memories.rows.values())

    assert _run(app, monkeypatch, "review", "--vault", "work") == 0
    statuses = sorted(m.status.value for m in store.memories.rows.values())
    assert statuses == ["active", "forgotten", "pending_review"]
    assert _run(app, monkeypatch, "review", "--vault", "personal") == 1


def test_review_reports_server_errors(
    app: App,
    paths: Paths,
    config: ClientConfig,
    tokens: MemoryTokenStore,
    auth: TokenFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_config(paths, config)
    tokens.set(SERVER, "work", auth("vault:work:write")["Authorization"].removeprefix("Bearer "))

    assert _run(app, monkeypatch, "review", "--vault", "work") == 2
    assert "not_found" in app.lines[-1]  # type: ignore[attr-defined]
