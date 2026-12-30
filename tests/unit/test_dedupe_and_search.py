"""Phase 4: duplicates, superseding, hybrid search and reindexing (fake embedder)."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from fallinbrain.api.deps import memory_service
from fallinbrain.domain.access import Principal
from fallinbrain.domain.memory import (
    CapturePolicy,
    Memory,
    MemoryContent,
    MemoryKind,
    MemorySource,
    MemoryStatus,
)
from fallinbrain.services.indexing import reindex
from fallinbrain.services.memories import (
    DedupePolicy,
    MemoryChanges,
    MemoryService,
    SaveOutcome,
    SaveResult,
    SearchRequest,
    adds_nothing,
    fuse,
)
from tests.fakes import FakeEmbedder, FakeStore

SCOPES = frozenset(
    f"vault:{vault}:{action}"
    for vault in ("personal", "work")
    for action in ("read", "write", "review")
)
PRINCIPAL = Principal(uuid4(), SCOPES)
SOURCE = MemorySource("test")
DEPLOY_OLD = MemoryContent(
    MemoryKind.DECISION,
    "Deploy target for the brain service",
    "The brain service runs with docker compose on the VPS host.",
)
DEPLOY_NEW = MemoryContent(
    MemoryKind.DECISION,
    "Deploy target for the brain service",
    "The brain service runs on k3s managed by Argo CD on the VPS host.",
)
UNRELATED = MemoryContent(
    MemoryKind.PREFERENCE, "Python tooling", "Prefer uv over pip and poetry for new projects."
)


@pytest.fixture
def store() -> FakeStore:
    store = FakeStore(embedder=FakeEmbedder(), dedupe=DedupePolicy(duplicate=0.97, supersede=0.7))
    store.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    store.vaults.add("work", "Work", CapturePolicy.REVIEW, ())
    personal = store.vaults.get_by_key("personal")
    assert personal is not None
    store.projects.add(personal.id, "brain", "Brain", ())
    store.projects.add(personal.id, "site", "Site", ())
    return store


def service(store: FakeStore) -> MemoryService:
    return memory_service(store.repositories())


def save(
    store: FakeStore, content: MemoryContent, vault: str = "personal", project: str | None = "brain"
) -> SaveResult:
    return service(store).save(PRINCIPAL, vault, content, SOURCE, project_key=project)


def status_of(store: FakeStore, memory: Memory) -> MemoryStatus:
    return store.memories.rows[memory.id].status


def test_identical_memory_is_not_stored_twice(store: FakeStore) -> None:
    first = save(store, DEPLOY_OLD)
    second = save(store, DEPLOY_OLD)

    assert first.outcome is SaveOutcome.CREATED
    assert second.outcome is SaveOutcome.DUPLICATE
    assert second.memory.id == first.memory.id
    assert len(store.memories.rows) == 1


def test_newer_version_supersedes_the_old_one(store: FakeStore) -> None:
    old = save(store, DEPLOY_OLD).memory

    result = save(store, DEPLOY_NEW)

    assert result.outcome is SaveOutcome.SUPERSEDED
    assert result.related is not None and result.related.id == old.id
    assert result.memory.supersedes_id == old.id
    assert status_of(store, old) is MemoryStatus.SUPERSEDED
    found = service(store).search(PRINCIPAL, "personal", SearchRequest())
    assert [m.id for m in found] == [result.memory.id]


def test_other_kind_project_or_topic_is_kept(store: FakeStore) -> None:
    save(store, DEPLOY_OLD)
    as_howto = MemoryContent(MemoryKind.HOWTO, DEPLOY_NEW.title, DEPLOY_NEW.body)

    assert save(store, as_howto).outcome is SaveOutcome.CREATED
    assert save(store, DEPLOY_OLD, project="site").outcome is SaveOutcome.CREATED
    assert save(store, DEPLOY_OLD, project=None).outcome is SaveOutcome.CREATED
    assert save(store, UNRELATED).outcome is SaveOutcome.CREATED
    assert all(m.status is MemoryStatus.ACTIVE for m in store.memories.rows.values())


def test_review_vault_supersedes_only_on_acceptance(store: FakeStore) -> None:
    old = save(store, DEPLOY_OLD, vault="work", project=None).memory
    service(store).accept(PRINCIPAL, "work", old.id)

    pending = save(store, DEPLOY_NEW, vault="work", project=None)
    again = save(store, DEPLOY_NEW, vault="work", project=None)

    assert pending.outcome is SaveOutcome.SUPERSEDED
    assert status_of(store, pending.memory) is MemoryStatus.PENDING_REVIEW
    assert status_of(store, old) is MemoryStatus.ACTIVE
    assert again.outcome is SaveOutcome.DUPLICATE  # the pending copy counts
    assert again.memory.id == pending.memory.id

    service(store).accept(PRINCIPAL, "work", pending.memory.id)

    assert status_of(store, old) is MemoryStatus.SUPERSEDED
    assert status_of(store, pending.memory) is MemoryStatus.ACTIVE


def test_without_embedder_every_save_is_new(store: FakeStore) -> None:
    store.embedder = None
    save(store, DEPLOY_OLD)
    assert save(store, DEPLOY_OLD).outcome is SaveOutcome.CREATED
    assert store.memories.embeddings == {}


def test_update_reembeds_and_forget_drops_the_vector(store: FakeStore) -> None:
    memory = save(store, DEPLOY_OLD).memory
    before = store.memories.embeddings[memory.id]

    service(store).update(PRINCIPAL, "personal", memory.id, MemoryChanges(body="Now on k3s."))
    assert store.memories.embeddings[memory.id] != before

    service(store).forget(PRINCIPAL, "personal", memory.id)
    assert memory.id not in store.memories.embeddings


def test_hybrid_search_finds_meaning_beyond_exact_words(store: FakeStore) -> None:
    tooling = save(store, UNRELATED).memory
    save(store, DEPLOY_OLD)

    # "tooling" is in the title only through the vector side; full-text needs every word.
    found = service(store).search(
        PRINCIPAL, "personal", SearchRequest(text="prefer uv for python packaging")
    )
    store.embedder = None
    lexical = service(store).search(
        PRINCIPAL, "personal", SearchRequest(text="prefer uv for python packaging")
    )

    assert [m.id for m in found] == [tooling.id]
    assert lexical == []


def test_hybrid_search_respects_filters_and_paging(store: FakeStore) -> None:
    tooling = save(store, UNRELATED).memory
    deploy = save(store, DEPLOY_OLD, project="site").memory

    def ids(**request: object) -> list[object]:
        found = service(store).search(PRINCIPAL, "personal", SearchRequest(**request))  # type: ignore[arg-type]
        return [memory.id for memory in found]

    assert ids(text="uv for new projects", kind=MemoryKind.PREFERENCE) == [tooling.id]
    assert ids(text="uv for new projects", kind=MemoryKind.DECISION) == []
    assert ids(text="docker compose vps host", project_key="site") == [deploy.id]
    assert ids(text="docker compose vps host", project_key="brain") == []
    assert ids(text="docker compose vps host", offset=5) == []


def test_fuse_rewards_agreement() -> None:
    now = datetime.now(UTC)
    a, b, c = (
        Memory(uuid4(), 1, None, None, MemoryStatus.ACTIVE, SOURCE, now, now) for _ in range(3)
    )

    assert fuse([[a, b], [c, b]])[0].id == b.id
    assert fuse([]) == []


def test_reindex_backfills_missing_vectors(store: FakeStore) -> None:
    embedder = store.embedder
    assert embedder is not None
    store.embedder = None
    first = save(store, DEPLOY_OLD).memory
    second = save(store, UNRELATED).memory
    forgotten = save(store, DEPLOY_NEW, project="site").memory
    service(store).forget(PRINCIPAL, "personal", forgotten.id)

    count = reindex(store.memories, embedder, store.tx, batch=1)

    assert count == 2
    assert set(store.memories.embeddings) == {first.id, second.id}
    assert reindex(store.memories, embedder, store.tx) == 0


def test_a_close_update_with_a_new_word_supersedes_instead_of_vanishing(
    store: FakeStore,
) -> None:
    store.dedupe = DedupePolicy(duplicate=0.5, supersede=0.5)
    old = save(store, MemoryContent(MemoryKind.FACT, "Python version", "Targets Python 3.11."))
    subset = save(store, MemoryContent(MemoryKind.FACT, "Python version", "Targets Python 3.11"))
    newer = save(store, MemoryContent(MemoryKind.FACT, "Python version", "Targets Python 3.12."))

    assert subset.outcome is SaveOutcome.DUPLICATE
    assert newer.outcome is SaveOutcome.SUPERSEDED
    assert newer.related is not None and newer.related.id == old.memory.id
    assert adds_nothing(DEPLOY_OLD, DEPLOY_OLD)
    assert not adds_nothing(DEPLOY_NEW, DEPLOY_OLD)
    assert not adds_nothing(DEPLOY_OLD, None)
