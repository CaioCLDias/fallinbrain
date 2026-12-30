"""Source memories and links over real PostgreSQL."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from fallinbrain.api.deps import Repositories, access_service
from fallinbrain.domain.memory import (
    CapturePolicy,
    LinkRelation,
    Location,
    MemoryContent,
    MemoryKind,
    MemoryQuery,
    MemorySource,
    MemoryStatus,
)
from fallinbrain.services.ports import NewMemory

TABLE = Location("postgres", "shop.orders.status", "https://db-console.example.com/orders")


def _add(repos: Repositories, vault_id: int, content: MemoryContent) -> NewMemory:
    return NewMemory(vault_id, None, content, MemoryStatus.ACTIVE, MemorySource("test"))


def test_location_round_trip_filters_and_lookup(repos: Repositories) -> None:
    vault = repos.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    source = repos.memories.add(
        _add(
            repos,
            vault.id,
            MemoryContent(MemoryKind.SOURCE, "Orders", "Order states.", ("billing",), TABLE),
        )
    )
    repos.memories.add(
        _add(repos, vault.id, MemoryContent(MemoryKind.FACT, "Fact", "Not a source."))
    )

    fetched = repos.memories.get(vault.id, source.id)
    by_system = repos.memories.search(vault.id, MemoryQuery(system="postgres"))
    by_tag = repos.memories.search(vault.id, MemoryQuery(tag="billing"))
    by_locator_text = repos.memories.search(vault.id, MemoryQuery(text="orders status"))
    same_place = repos.memories.find_by_location(
        vault.id, Location("postgres", "shop.orders.status"), (MemoryStatus.ACTIVE,)
    )

    assert fetched is not None and fetched.content is not None
    assert fetched.content.location == TABLE
    assert [m.id for m in by_system] == [m.id for m in by_tag] == [source.id]
    assert [m.id for m in by_locator_text] == [source.id]
    assert [m.id for m in same_place] == [source.id]


def test_database_refuses_a_location_on_other_kinds(repos: Repositories, db: Session) -> None:
    vault = repos.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    memory = repos.memories.add(
        _add(repos, vault.id, MemoryContent(MemoryKind.FACT, "Fact", "Plain."))
    )

    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(
            text(
                "UPDATE memories SET location_system = 'x', location_locator = 'y' WHERE id = :id"
            ),
            {"id": memory.id},
        )


def test_links_move_and_go(repos: Repositories) -> None:
    vault = repos.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    old, new, task = (
        repos.memories.add(_add(repos, vault.id, MemoryContent(MemoryKind.FACT, t, "Body.")))
        for t in ("Old", "New", "Task")
    )
    repos.links.add(vault.id, task.id, old.id, LinkRelation.DOCUMENTED_IN)
    repos.links.add(vault.id, task.id, new.id, LinkRelation.DOCUMENTED_IN)
    repos.links.add(vault.id, old.id, new.id, LinkRelation.RELATES_TO)

    repos.links.move(old.id, new.id)
    after_move = repos.links.of([new.id])
    repos.links.delete_for(new.id)

    assert [(link.from_id, link.to_id) for link in after_move] == [(task.id, new.id)]
    assert repos.links.of([task.id, old.id, new.id]) == []


def test_where_over_postgres(db_client: TestClient, repos: Repositories, db: Session) -> None:
    repos.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    issued = access_service(repos).issue(
        "test", ["vault:personal:read", "vault:personal:write"], issued_by=None
    )
    db.commit()
    headers = {"Authorization": f"Bearer {issued.token}"}
    source = db_client.post(
        "/v1/vaults/personal/memories",
        json={
            "kind": "source",
            "title": "Refund state",
            "body": "Refunds are tracked per order.",
            "location": {"system": "postgres", "locator": "shop.refunds.state"},
            "source": {"client": "test"},
        },
        headers=headers,
    ).json()
    task = db_client.post(
        "/v1/vaults/personal/memories",
        json={
            "kind": "fact",
            "title": "Task SUP-3: refunds never arrive",
            "body": "Customers wait weeks for refunds.",
            "source": {"client": "test"},
        },
        headers=headers,
    ).json()
    linked = db_client.post(
        f"/v1/vaults/personal/memories/{task['id']}/links",
        json={"to": source["id"], "relation": "documented_in"},
        headers=headers,
    )

    hits = db_client.get("/v1/where?topic=refunds never arrive", headers=headers).json()

    assert linked.status_code == 201
    assert [hit["source"]["id"] for hit in hits] == [source["id"]]
    assert hits[0]["via"]["id"] == task["id"]
