import json
import subprocess
from typing import Any

import pytest

from fallinbrain.client import distill
from fallinbrain.client.candidates import Candidate
from fallinbrain.client.distill import (
    AnthropicApiDistiller,
    ClaudeCliDistiller,
    DistillError,
    NoopDistiller,
    anthropic_available,
    choose_distiller,
)

ITEM = {"kind": "fact", "title": "T", "body": "B"}


def _fake_run(
    monkeypatch: pytest.MonkeyPatch, stdout: str, returncode: int = 0
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append({"command": command, **kwargs})
        return subprocess.CompletedProcess(command, returncode, stdout, "")

    monkeypatch.setattr("subprocess.run", run)
    return calls


def test_claude_cli_distiller(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_run(monkeypatch, json.dumps({"result": json.dumps([ITEM]), "is_error": False}))

    result = ClaudeCliDistiller("claude").distill("User: hi")

    assert result == [Candidate("fact", "T", "B")]
    [call] = calls
    assert call["env"]["FALLINBRAIN_HOOKS"] == "off"  # its own session must not capture
    assert call["command"][call["command"].index("--tools") + 1] == ""
    assert "--no-session-persistence" in call["command"]
    assert "User: hi" in call["input"]


@pytest.mark.parametrize(
    ("stdout", "returncode"),
    [("", 1), ("not json", 0), (json.dumps({"is_error": True}), 0), ("[]", 0)],
)
def test_claude_cli_distiller_errors(
    monkeypatch: pytest.MonkeyPatch, stdout: str, returncode: int
) -> None:
    _fake_run(monkeypatch, stdout, returncode)
    with pytest.raises(DistillError):
        ClaudeCliDistiller("claude").distill("x")


def test_claude_cli_distiller_missing_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(*_args: object, **_kwargs: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr("subprocess.run", run)
    with pytest.raises(DistillError, match="failed to run"):
        ClaudeCliDistiller("claude").distill("x")


def test_choose_distiller(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in distill.API_KEY_ENVS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("shutil.which", lambda _name: "/bin/claude")
    assert isinstance(choose_distiller("auto"), ClaudeCliDistiller)
    assert isinstance(choose_distiller("none"), NoopDistiller)
    assert isinstance(choose_distiller("anthropic"), AnthropicApiDistiller)

    monkeypatch.setattr("shutil.which", lambda _name: None)
    assert isinstance(choose_distiller("auto"), NoopDistiller)
    with pytest.raises(DistillError, match="claude CLI"):
        choose_distiller("claude-cli")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")
    assert isinstance(choose_distiller("auto"), AnthropicApiDistiller)


def test_anthropic_available_needs_credentials() -> None:
    assert not anthropic_available({})
    assert anthropic_available({"ANTHROPIC_PROFILE": "default"})


def test_noop_distiller() -> None:
    assert NoopDistiller().distill("anything") == []


def test_anthropic_distiller_parses_structured_output(monkeypatch: pytest.MonkeyPatch) -> None:
    from fallinbrain.client import anthropic_api  # noqa: PLC0415

    captured: dict[str, Any] = {}

    class Response:
        stop_reason = "end_turn"
        parsed_output = anthropic_api._Result(
            memories=[anthropic_api._Memory(kind="fact", title="T", body="B", tags=[])]
        )

    class Messages:
        def parse(self, **kwargs: Any) -> Response:
            captured.update(kwargs)
            return Response()

    class Client:
        messages = Messages()

    monkeypatch.setattr("anthropic.Anthropic", Client)

    assert AnthropicApiDistiller().distill("User: hi") == [Candidate("fact", "T", "B")]
    assert captured["model"] == "claude-haiku-5-5"
    assert captured["output_format"] is anthropic_api._Result

    Response.stop_reason = "max_tokens"
    with pytest.raises(DistillError, match="max_tokens"):
        AnthropicApiDistiller().distill("User: hi")
