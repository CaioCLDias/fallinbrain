"""Candidate memories proposed by a distiller, validated before anything is sent."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from fallinbrain.core.errors import InvalidInputError
from fallinbrain.domain.memory import MemoryContent, MemoryKind

MAX_CANDIDATES = 8
_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


@dataclass(frozen=True)
class Candidate:
    kind: str
    title: str
    body: str
    tags: tuple[str, ...] = ()

    def text(self) -> str:
        return "\n".join([self.title, self.body, *self.tags])

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "title": self.title, "body": self.body, "tags": list(self.tags)}


def _candidate(raw: object) -> Candidate | None:
    """A valid candidate, or ``None`` for anything malformed (dropped, never repaired)."""
    if not isinstance(raw, dict):
        return None
    kind, title, body = raw.get("kind"), raw.get("title"), raw.get("body")
    tags = raw.get("tags", [])
    if not (isinstance(kind, str) and isinstance(title, str) and isinstance(body, str)):
        return None
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        return None
    try:
        content = MemoryContent(MemoryKind(kind), title.strip(), body.strip(), tuple(tags))
    except (ValueError, InvalidInputError):
        return None
    return Candidate(content.kind.value, content.title, content.body, content.tags)


def candidates_from(items: Sequence[object]) -> list[Candidate]:
    found = [candidate for item in items if (candidate := _candidate(item))]
    return found[:MAX_CANDIDATES]


def parse_candidates(text: str) -> list[Candidate]:
    """Read a JSON array (optionally inside a code fence, or under ``"memories"``)."""
    cleaned = _FENCE.sub("", text.strip())
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = data.get("memories", [])
    return candidates_from(data) if isinstance(data, list) else []
