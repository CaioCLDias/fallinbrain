from uuid import uuid4

import pytest

from fallinbrain.core.errors import InvalidInputError
from fallinbrain.core.security import Sha256TokenIssuer
from fallinbrain.domain.access import Principal, VaultAction, parse_scope
from fallinbrain.domain.memory import (
    Location,
    MemoryContent,
    MemoryKind,
    normalise_git_remote,
    validate_key,
)


@pytest.mark.parametrize(
    "remote",
    [
        "git@github.com:CaioCLDias/fallinbrain.git",
        "https://github.com/CaioCLDias/fallinbrain",
        "https://user@github.com/caiocldias/fallinbrain.git/",
        "ssh://git@github.com:22/CaioCLDias/fallinbrain.git",
    ],
)
def test_git_remotes_normalise_to_host_owner_repo(remote: str) -> None:
    assert normalise_git_remote(remote) == "github.com/caiocldias/fallinbrain"


@pytest.mark.parametrize("key", ["personal", "work", "a", "client-1"])
def test_valid_keys(key: str) -> None:
    assert validate_key(key, "vault") == key


@pytest.mark.parametrize("key", ["", "Personal", "-x", "a b", "a:b", "x" * 64])
def test_invalid_keys(key: str) -> None:
    with pytest.raises(InvalidInputError):
        validate_key(key, "vault")


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [("admin", "admin"), ("vault:work:read", "vault:work:read")],
)
def test_parse_scope(raw: str, canonical: str) -> None:
    assert parse_scope(raw) == canonical


@pytest.mark.parametrize("raw", ["root", "vault:work", "vault:work:delete", "vault:Work:read"])
def test_parse_scope_rejects_unknown(raw: str) -> None:
    with pytest.raises(InvalidInputError):
        parse_scope(raw)


def test_principal_actions_do_not_imply_each_other() -> None:
    principal = Principal(credential_id=uuid4(), scopes=frozenset({"vault:work:write"}))

    assert principal.can("work", VaultAction.WRITE)
    assert not principal.can("work", VaultAction.READ)
    assert not principal.is_admin
    assert principal.vault_keys() == {"work"}


@pytest.mark.parametrize(
    ("title", "body", "tags"),
    [
        ("", "body", ()),
        ("t", "", ()),
        ("t", "x" * 1501, ()),
        ("t", "b", ("",)),
        ("t", "b", ("x",) * 21),
    ],
)
def test_memory_content_limits(title: str, body: str, tags: tuple[str, ...]) -> None:
    with pytest.raises(InvalidInputError):
        MemoryContent(MemoryKind.FACT, title, body, tags)


def test_tokens_are_random_prefixed_and_hash_deterministically() -> None:
    issuer = Sha256TokenIssuer()
    token, prefix = issuer.new_token()
    other, _ = issuer.new_token()

    assert token.startswith("fb_") and token.startswith(prefix) and token != other
    assert issuer.hash(token) == issuer.hash(token) != issuer.hash(other)


@pytest.mark.parametrize(
    ("system", "locator", "url"),
    [
        ("Postgres", "a.b", None),
        ("", "a.b", None),
        ("x" * 41, "a.b", None),
        ("postgres", " ", None),
        ("postgres", "a\nb", None),
        ("postgres", "x" * 301, None),
        ("postgres", "a.b", "ftp://host/file"),
        ("postgres", "a.b", "https://user:secret@host/x"),
        ("postgres", "a.b", "https://host/a b"),
        ("postgres", "a.b", "https://host/" + "x" * 500),
    ],
)
def test_invalid_locations(system: str, locator: str, url: str | None) -> None:
    with pytest.raises(InvalidInputError):
        Location(system, locator, url)


def test_location_search_text_splits_the_locator() -> None:
    location = Location(
        "gcp-logging", "resource.type=k8s_container/checkout", "https://x.example.com/@me"
    )

    assert location.text().startswith("gcp-logging resource.type=k8s_container/checkout")
    assert location.search_text().endswith("resource type k8s container checkout")


def test_only_sources_carry_a_location() -> None:
    place = Location("slack", "#support")

    with pytest.raises(InvalidInputError, match="needs a location"):
        MemoryContent(MemoryKind.SOURCE, "Support channel", "Where customers ask.")
    with pytest.raises(InvalidInputError, match="Only source memories"):
        MemoryContent(MemoryKind.FACT, "Support channel", "Where customers ask.", location=place)
    assert (
        "#support"
        in MemoryContent(
            MemoryKind.SOURCE, "Support channel", "Where customers ask.", location=place
        ).searchable_text()
    )
