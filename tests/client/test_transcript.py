import json
from pathlib import Path

from fallinbrain.client.transcript import chunks, read_slice


def _write(path: Path, entries: list[object]) -> None:
    path.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n", encoding="utf-8")


def test_read_slice_keeps_only_conversation_text(tmp_path: Path) -> None:
    transcript = tmp_path / "session.jsonl"
    _write(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "Why FTS first?"}},
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "hidden"},
                        {"type": "text", "text": "Because vectors come later."},
                        {"type": "tool_use", "name": "Read", "input": {"path": "x"}},
                    ],
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": [{"type": "tool_result", "content": "s"}]},
            },
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": "meta"}},
            {"type": "user", "message": {"role": "user", "content": "<command-name>/x"}},
            {"type": "summary", "summary": "ignored"},
        ],
    )
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write("{broken json\n")

    piece = read_slice(transcript)

    assert piece.text == "User: Why FTS first?\n\nAssistant: Because vectors come later."
    assert piece.next_line == 7


def test_read_slice_resumes_from_a_line(tmp_path: Path) -> None:
    transcript = tmp_path / "session.jsonl"
    _write(
        transcript,
        [
            {"type": "user", "message": {"role": "user", "content": "old"}},
            {"type": "user", "message": {"role": "user", "content": "new"}},
        ],
    )

    assert read_slice(transcript, 1).text == "User: new"
    assert read_slice(transcript, 2).text == ""


def test_chunks_split_on_paragraphs_and_keep_the_latest() -> None:
    text = "\n\n".join(["a" * 40, "b" * 40, "c" * 40, "d" * 130])

    pieces = chunks(text, 100, keep_last=10)

    assert all(len(piece) <= 100 for piece in pieces)
    assert "".join(pieces).replace("\n", "") == text.replace("\n", "")
    assert chunks(text, 100, keep_last=1) == ["d" * 30]
