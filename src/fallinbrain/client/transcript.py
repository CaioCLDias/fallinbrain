"""Read the conversation text of a Claude Code session transcript (JSON lines).

Only what the user typed and what the assistant wrote is kept. Tool inputs and results
(file contents, command output) are left out: they are where secrets and client code live,
and the decisions worth remembering are stated in the conversation itself.
"""

import json
from dataclasses import dataclass
from pathlib import Path

ROLES = {"user": "User", "assistant": "Assistant"}


@dataclass(frozen=True)
class Slice:
    text: str
    next_line: int


def _text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    return "\n".join(parts)


def _line_text(line: str) -> str | None:
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(entry, dict) or entry.get("isMeta") or entry.get("isSidechain"):
        return None
    message = entry.get("message")
    role = ROLES.get(str(entry.get("type")))
    if role is None or not isinstance(message, dict):
        return None
    text = _text_of(message.get("content")).strip()
    if not text or text.startswith("<command-") or text.startswith("<local-command"):
        return None
    return f"{role}: {text}"


def read_slice(path: Path, start_line: int = 0) -> Slice:
    """Conversation text from line ``start_line`` on, and the line to start from next time."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    texts = [text for line in lines[start_line:] if (text := _line_text(line))]
    return Slice("\n\n".join(texts), len(lines))


def chunks(text: str, size: int, keep_last: int) -> list[str]:
    """Split at paragraph boundaries into pieces of at most ``size`` characters, keeping the
    most recent ``keep_last`` pieces. A single oversized paragraph is cut hard."""
    pieces: list[str] = []
    current = ""
    for whole in text.split("\n\n"):
        paragraph = whole
        while len(paragraph) > size:
            if current:
                pieces.append(current)
                current = ""
            pieces.append(paragraph[:size])
            paragraph = paragraph[size:]
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) > size:
            pieces.append(current)
            current = paragraph
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces[-keep_last:]
