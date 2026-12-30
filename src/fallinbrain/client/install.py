"""Add or remove the fallinbrain hooks in a Claude Code settings file."""

import json
import shutil
import sys
from pathlib import Path
from typing import Any

MARKER = "fallinbrain.client hook"
HOOKS = (
    ("SessionStart", "session-start", 15),
    ("PreCompact", "capture", 30),
    ("SessionEnd", "capture", 30),
)


def default_settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def hook_command(action: str, python: str | None = None) -> str:
    executable = Path(python or sys.executable).as_posix()
    return f'"{executable}" -m fallinbrain.client hook {action}'


def _is_ours(group: object) -> bool:
    return isinstance(group, dict) and any(
        isinstance(hook, dict) and MARKER in str(hook.get("command", ""))
        for hook in group.get("hooks", [])
    )


def _load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not hold a JSON object")
    return data


def _without_ours(settings: dict[str, Any]) -> dict[str, Any]:
    hooks = settings.get("hooks", {})
    cleaned: dict[str, Any] = {}
    for event, groups in hooks.items():
        kept = [group for group in groups if not _is_ours(group)]
        if kept:
            cleaned[event] = kept
    result = {key: value for key, value in settings.items() if key != "hooks"}
    if cleaned:
        result["hooks"] = cleaned
    return result


def with_hooks(settings: dict[str, Any], python: str | None = None) -> dict[str, Any]:
    result = _without_ours(settings)
    hooks: dict[str, Any] = result.setdefault("hooks", {})
    for event, action, timeout in HOOKS:
        hooks.setdefault(event, []).append(
            {
                "hooks": [
                    {"type": "command", "command": hook_command(action, python), "timeout": timeout}
                ]
            }
        )
    return result


def _save(path: Path, settings: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(path.name + ".fallinbrain.bak")
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


def install(path: Path) -> None:
    _save(path, with_hooks(_load(path)))


def uninstall(path: Path) -> bool:
    """Remove our hooks. Returns ``False`` when there were none."""
    settings = _load(path)
    cleaned = _without_ours(settings)
    if cleaned == settings:
        return False
    _save(path, cleaned)
    return True
