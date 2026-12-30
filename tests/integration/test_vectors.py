"""pgvector over real PostgreSQL: nearest neighbours, dedupe, hybrid search, reindex."""

from collections.abc import Callable

import pytest
from sqlalchemy.orm import Session

from fallinbrain import admin_cli
from fallinbrain.api.deps import (
    Repositories,
    access_service,
    memory_service,
    sqlalchemy_repositories,
)
from fallinbrain.domain.access import Principal
from fallinbrain.domain.memory import (
    CapturePolicy,
    MemoryContent,
    MemoryKind,
    MemorySource,
    MemoryStatus,
)
from fallinbrain.services.memories import DedupePolicy, SaveOutcome, SearchRequest
from fallinbrain.services.ports import NewMemory, SimilarQuery
from tests.fakes import FakeEmbedder

SCOPES = ["vault:personal:read", "vault:personal:write", "vault:personal:review"]
SOURCE = MemorySource("test")
EMBEDDER = FakeEmbedder()


def content(title: str, body: str, kind: MemoryKind = MemoryKind.DECISION) -> MemoryContent:
    return MemoryContent(kind, title, body)


@pytest.fixture
def vector_repos(db: Session) -> Repositories:
    return sqlalchemy_repositories(db, EMBEDDER, DedupePolicy(duplicate=0.97, supersede=0.6))


def test_similar_filters_and_orders_by_cosine(vector_repos: Repositories) -> None:
    repos = vector_repos
    vault = repos.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    other = repos.vaults.add("work", "Work", CapturePolicy.REVIEW, ())
    project = repos.projects.add(vault.id, "brain", "Brain", ())
    texts = {
        "exact": ("Deploy", "brain runs on k3s with argo"),
        "close": ("Deploy", "brain runs on k3s"),
        "far": ("Tooling", "prefer uv over pip"),
    }
    ids = {}
    for name, (title, body) in texts.items():
        [vector] = EMBEDDER.embed([f"{title}\n{body}"])
        memory = repos.memories.add(
            NewMemory(
                vault.id, project.id, content(title, body), MemoryStatus.ACTIVE, SOURCE, vector
            )
        )
        ids[name] = memory.id
    [query] = EMBEDDER.embed(["Deploy\nbrain runs on k3s with argo"])
    repos.memories.add(
        NewMemory(other.id, None, content("Deploy", "x"), MemoryStatus.ACTIVE, SOURCE, query)
    )

    hits = repos.memories.similar(vault.id, SimilarQuery(query, project_id=project.id))
    vault_level = repos.memories.similar(vault.id, SimilarQuery(query, project_id=None))
    any_project = repos.memories.similar(vault.id, SimilarQuery(query, any_project=True))
    strict = repos.memories.similar(
        vault.id, SimilarQuery(query, any_project=True, min_similarity=0.9)
    )
    by_kind = repos.memories.similar(
        vault.id, SimilarQuery(query, any_project=True, kind=MemoryKind.FACT)
    )

    assert [hit.memory.id for hit in hits] == [ids["exact"], ids["close"], ids["far"]]
    assert hits[0].similarity == pytest.approx(1.0)
    assert hits[0].similarity > hits[1].similarity > hits[2].similarity
    assert vault_level == []
    assert len(any_project) == 3
    assert [hit.memory.id for hit in strict] == [ids["exact"]]
    assert by_kind == []


def test_dedupe_supersede_and_hybrid_search(vector_repos: Repositories) -> None:
    vector_repos.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    credential = access_service(vector_repos).issue("test", SCOPES, issued_by=None).credential
    principal = Principal(credential.id, frozenset(credential.scopes))
    service = memory_service(vector_repos)
    old = content("Deploy target", "The brain service runs with docker compose on the VPS.")
    new = content("Deploy target", "The brain service runs on k3s with Argo CD on the VPS.")

    first = service.save(principal, "personal", old, SOURCE)
    again = service.save(principal, "personal", old, SOURCE)
    newer = service.save(principal, "personal", new, SOURCE)
    found = service.search(principal, "personal", SearchRequest(text="argo deploy target"))
    history = service.search(
        principal, "personal", SearchRequest(statuses=(MemoryStatus.SUPERSEDED,))
    )

    assert (first.outcome, again.outcome, newer.outcome) == (
        SaveOutcome.CREATED,
        SaveOutcome.DUPLICATE,
        SaveOutcome.SUPERSEDED,
    )
    assert again.memory.id == first.memory.id
    assert newer.memory.supersedes_id == first.memory.id
    assert [m.id for m in found] == [newer.memory.id]
    assert [m.id for m in history] == [first.memory.id]

    service.forget(principal, "personal", newer.memory.id)
    assert vector_repos.memories.without_embedding(10) == []  # forgotten: no content, no vector


def test_reindex_command_backfills(
    db: Session,
    session_factory: Callable[[], Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plain = sqlalchemy_repositories(db)
    vault = plain.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    memory = plain.memories.add(
        NewMemory(
            vault.id, None, content("Old", "Saved before phase 4."), MemoryStatus.ACTIVE, SOURCE
        )
    )
    db.commit()
    monkeypatch.setattr(admin_cli, "get_session_factory", lambda: session_factory)

    monkeypatch.setattr(admin_cli, "get_embedder", lambda: None)
    assert admin_cli.main(["reindex"]) == 0
    assert "Embeddings are off" in capsys.readouterr().out

    monkeypatch.setattr(admin_cli, "get_embedder", lambda: EMBEDDER)
    assert admin_cli.main(["reindex"]) == 0
    assert "Embedded 1 memories." in capsys.readouterr().out
    db.expire_all()
    assert plain.memories.without_embedding(10) == []
    [hit] = plain.memories.similar(
        vault.id, SimilarQuery(EMBEDDER.embed(["Old\nSaved before phase 4."])[0])
    )
    assert hit.memory.id == memory.id
