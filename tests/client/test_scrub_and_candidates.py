import json

from fallinbrain.client.candidates import MAX_CANDIDATES, Candidate, parse_candidates
from fallinbrain.client.scrub import is_clean, mask
from tests import fake_secrets


def test_mask_redacts_secrets_and_denylist_but_keeps_context() -> None:
    text = (
        f"Deploy with {fake_secrets.GITHUB_TOKEN} and {fake_secrets.PASSWORD_ASSIGNMENT} "
        "for Project-Falcon."
    )

    masked, rules = mask(text, ["project-falcon"])

    assert fake_secrets.GITHUB_TOKEN not in masked
    assert "hunter2024" not in masked
    assert "password = [REDACTED:credential_assignment]" in masked
    assert "[REDACTED:denylist]" in masked
    assert set(rules) >= {"github_token", "credential_assignment", "denylist"}


def test_mask_leaves_clean_text_alone() -> None:
    assert mask("Use uv for Python projects.", []) == ("Use uv for Python projects.", [])


def test_is_clean() -> None:
    ok = Candidate("preference", "Use uv", "Manage Python projects with uv.")
    leaky = Candidate("howto", "Login", f"Use {fake_secrets.AWS_ACCESS_KEY}.")
    redacted = Candidate("fact", "Key", "The key is [REDACTED:github_token].")
    client = Candidate("fact", "Client", "Project-Falcon uses Kafka.")

    assert is_clean(ok, [])
    assert not is_clean(leaky, [])
    assert not is_clean(redacted, [])
    assert not is_clean(client, ["project-falcon"])


def test_parse_candidates_accepts_fences_and_wrappers() -> None:
    item = {"kind": "decision", "title": "Pick FTS", "body": "Vectors later.", "tags": ["db"]}

    fenced = parse_candidates("```json\n" + json.dumps([item]) + "\n```")
    wrapped = parse_candidates(json.dumps({"memories": [item]}))

    assert fenced == wrapped == [Candidate("decision", "Pick FTS", "Vectors later.", ("db",))]


def test_parse_candidates_drops_invalid_items_and_caps() -> None:
    good = {"kind": "fact", "title": "T", "body": "B"}
    bad = [
        {"kind": "gossip", "title": "T", "body": "B"},
        {"kind": "fact", "title": "", "body": "B"},
        {"kind": "fact", "title": "T", "body": "x" * 2000},
        {"kind": "fact", "title": "T", "body": "B", "tags": "one"},
        {"kind": "fact", "title": 1, "body": "B"},
        "text",
    ]

    assert parse_candidates(json.dumps(bad)) == []
    assert len(parse_candidates(json.dumps([good] * 20))) == MAX_CANDIDATES
    assert parse_candidates("not json") == []
    assert parse_candidates('"a string"') == []


def test_source_candidates_carry_a_location() -> None:
    raw = [
        {
            "kind": "source",
            "title": "Refund state",
            "body": "Refunds are tracked in the refunds table.",
            "location": {"system": " Postgres ", "locator": " shop.refunds.state "},
        },
        {"kind": "source", "title": "No place", "body": "Missing location."},
        {"kind": "fact", "title": "Fact", "body": "Stray location.", "location": {"system": "x"}},
        {"kind": "source", "title": "Bad", "body": "Not an object.", "location": "slack"},
        {
            "kind": "source",
            "title": "Bad url",
            "body": "Url is a number.",
            "location": {"system": "x", "locator": "y", "url": 5},
        },
    ]

    [candidate] = parse_candidates(json.dumps(raw))

    assert candidate.location is not None
    assert (candidate.location.system, candidate.location.locator) == (
        "postgres",
        "shop.refunds.state",
    )
    assert candidate.to_json()["location"] == {
        "system": "postgres",
        "locator": "shop.refunds.state",
    }
    assert "shop.refunds.state" in candidate.text()


def test_locator_with_a_secret_is_not_clean() -> None:
    raw = {
        "kind": "source",
        "title": "Database",
        "body": "The main database.",
        "location": {
            "system": "postgres",
            "locator": "main",
            "url": "https://db.example.com/" + fake_secrets.GITHUB_TOKEN,
        },
    }

    [candidate] = parse_candidates(json.dumps([raw]))

    assert not is_clean(candidate, [])
