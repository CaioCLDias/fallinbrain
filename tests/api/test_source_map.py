"""Source memories, links between memories, where_is and role playbooks over REST."""

from typing import Any

from fastapi.testclient import TestClient

from fallinbrain.domain.memory import MemoryStatus
from tests import fake_secrets
from tests.conftest import TokenFactory
from tests.fakes import FakeStore

READ_WRITE = ("vault:personal:read", "vault:personal:write")
ORDERS_TABLE = {"system": "postgres", "locator": "shop.orders.status"}


def save(
    client: TestClient,
    headers: dict[str, str],
    vault: str = "personal",
    expect: int = 201,
    **fields: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": "source",
        "title": "Order status lives in the orders table",
        "body": "Column status holds the order state; payment failures set it to failed.",
        "location": ORDERS_TABLE,
        "source": {"client": "test"},
    } | fields
    response = client.post(f"/v1/vaults/{vault}/memories", json=body, headers=headers)
    assert response.status_code == expect, response.text
    result: dict[str, Any] = response.json()
    return result


def task(client: TestClient, headers: dict[str, str], vault: str = "personal") -> dict[str, Any]:
    return save(
        client,
        headers,
        vault,
        kind="fact",
        title="Task SUP-12: refunds stuck after payment failure",
        body="Customers report refunds that never arrive after a failed card payment.",
        location=None,
    )


def link(
    client: TestClient,
    headers: dict[str, str],
    from_id: str,
    to_id: str,
    relation: str = "relates_to",
    vault: str = "personal",
) -> Any:
    return client.post(
        f"/v1/vaults/{vault}/memories/{from_id}/links",
        json={"to": to_id, "relation": relation},
        headers=headers,
    )


def test_source_memory_keeps_its_location(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)

    saved = save(
        client,
        headers,
        location={**ORDERS_TABLE, "url": "https://db-console.example.com/orders"},
    )
    fetched = client.get(f"/v1/vaults/personal/memories/{saved['id']}", headers=headers).json()

    assert saved["kind"] == "source"
    assert fetched["location"] == {
        "system": "postgres",
        "locator": "shop.orders.status",
        "url": "https://db-console.example.com/orders",
    }


def test_location_rules(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)

    missing = save(client, headers, expect=422, location=None)
    on_fact = save(client, headers, expect=422, kind="fact")
    bad_system = save(client, headers, expect=422, location={"system": "Post Gres", "locator": "x"})
    credentials_in_url = save(
        client,
        headers,
        expect=422,
        location={**ORDERS_TABLE, "url": "https://user:pw@db.example.com/x"},
    )

    assert missing["error"]["code"] == "invalid_input"
    assert "needs a location" in missing["error"]["message"]
    assert "Only source memories" in on_fact["error"]["message"]
    assert bad_system["error"]["code"] == credentials_in_url["error"]["code"] == "invalid_input"


def test_secret_in_a_locator_is_rejected(client: TestClient, auth: TokenFactory) -> None:
    rejected = save(
        client,
        auth(*READ_WRITE),
        expect=422,
        location={"system": "postgres", "locator": fake_secrets.URL_WITH_PASSWORD},
    )

    assert rejected["error"]["code"] == "secret_detected"


def test_denylisted_term_in_a_locator_is_rejected(client: TestClient, auth: TokenFactory) -> None:
    rejected = save(
        client,
        auth("vault:work:write"),
        vault="work",
        expect=422,
        location={"system": "slack", "locator": "#acme-support"},
    )

    assert rejected["error"]["code"] == "denylisted_term"


def test_same_location_is_the_same_source(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)

    first = save(client, headers)
    again = client.post(
        "/v1/vaults/personal/memories",
        json={
            "kind": "source",
            "title": first["title"],
            "body": first["body"],
            "location": ORDERS_TABLE,
            "source": {"client": "test"},
        },
        headers=headers,
    )
    updated = save(
        client,
        headers,
        body="Column status holds the order state; refunds use the refund_pending state.",
    )
    other_column = save(
        client, headers, location={"system": "postgres", "locator": "shop.orders.total"}
    )

    assert again.status_code == 200
    assert again.json()["outcome"] == "duplicate"
    assert updated["outcome"] == "superseded"
    assert updated["related"] == first["id"]
    assert other_column["outcome"] == "created"


def test_search_filters_by_system_and_tag(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)
    save(client, headers, tags=["billing"])
    save(
        client,
        headers,
        title="Checkout errors are in the checkout service logs",
        body="Payment failures log at error level with the order id.",
        location={"system": "datadog", "locator": "service:checkout status:error"},
    )

    datadog = client.get("/v1/vaults/personal/memories?system=datadog", headers=headers).json()
    billing = client.get("/v1/vaults/personal/memories?tag=billing", headers=headers).json()

    assert [memory["location"]["system"] for memory in datadog] == ["datadog"]
    assert [memory["location"]["system"] for memory in billing] == ["postgres"]


def test_changing_kind_away_from_source_drops_the_location(
    client: TestClient, auth: TokenFactory
) -> None:
    headers = auth(*READ_WRITE)
    saved = save(client, headers)
    url = f"/v1/vaults/personal/memories/{saved['id']}"

    moved = client.patch(
        url,
        json={"location": {"system": "postgres", "locator": "shop.orders.state"}},
        headers=headers,
    ).json()
    as_fact = client.patch(url, json={"kind": "fact"}, headers=headers).json()

    assert moved["location"]["locator"] == "shop.orders.state"
    assert as_fact["kind"] == "fact"
    assert as_fact["location"] is None


def test_link_and_list_both_directions(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)
    source = save(client, headers)
    issue = task(client, headers)

    created = link(client, headers, issue["id"], source["id"], "documented_in")
    repeated = link(client, headers, issue["id"], source["id"], "documented_in")
    from_task = client.get(f"/v1/vaults/personal/memories/{issue['id']}/links", headers=headers)
    from_source = client.get(f"/v1/vaults/personal/memories/{source['id']}/links", headers=headers)

    assert created.status_code == 201
    assert repeated.json()["id"] == created.json()["id"]
    [outgoing] = from_task.json()
    [incoming] = from_source.json()
    assert outgoing["direction"] == "outgoing"
    assert outgoing["memory"]["id"] == source["id"]
    assert outgoing["link"]["relation"] == "documented_in"
    assert incoming["direction"] == "incoming"
    assert incoming["memory"]["id"] == issue["id"]


def test_link_rules(client: TestClient, auth: TokenFactory, store: FakeStore) -> None:
    headers = auth(*READ_WRITE)
    reader = auth("vault:personal:read")
    source = save(client, headers)
    issue = task(client, headers)
    elsewhere = task(client, auth("vault:work:write"), vault="work")

    self_link = link(client, headers, source["id"], source["id"])
    cross_vault = link(client, headers, issue["id"], elsewhere["id"])
    read_only = link(client, reader, issue["id"], source["id"])
    client.delete(f"/v1/vaults/personal/memories/{source['id']}", headers=headers)
    forgotten = link(client, headers, issue["id"], source["id"])

    assert self_link.status_code == 422
    assert cross_vault.status_code == 404
    assert read_only.status_code == 404
    assert forgotten.status_code == 409
    assert store.links.rows == {}


def test_unlink(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)
    source = save(client, headers)
    issue = task(client, headers)
    link_id = link(client, headers, issue["id"], source["id"]).json()["id"]

    removed = client.delete(f"/v1/vaults/personal/links/{link_id}", headers=headers)
    again = client.delete(f"/v1/vaults/personal/links/{link_id}", headers=headers)
    wrong_vault = client.delete(
        f"/v1/vaults/work/links/{link_id}", headers=auth("vault:work:write")
    )

    assert removed.status_code == 204
    assert again.status_code == wrong_vault.status_code == 404
    assert (
        client.get(f"/v1/vaults/personal/memories/{issue['id']}/links", headers=headers).json()
        == []
    )


def test_links_follow_the_newer_version_and_go_with_forget(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    headers = auth(*READ_WRITE)
    first = save(client, headers)
    issue = task(client, headers)
    link(client, headers, issue["id"], first["id"], "documented_in")

    newer = save(client, headers, body="Column status holds the order state and the refund state.")
    linked = client.get(f"/v1/vaults/personal/memories/{issue['id']}/links", headers=headers).json()
    client.delete(f"/v1/vaults/personal/memories/{newer['id']}", headers=headers)

    assert newer["outcome"] == "superseded"
    assert [item["memory"]["id"] for item in linked] == [newer["id"]]
    assert store.links.rows == {}


def test_links_hide_memories_that_are_not_active(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    headers = auth(*READ_WRITE)
    source = save(client, headers)
    issue = task(client, headers)
    link(client, headers, issue["id"], source["id"])
    store.memories.set_status(
        store.memories.rows[next(iter(store.memories.rows))].id, MemoryStatus.PENDING_REVIEW
    )

    linked = client.get(f"/v1/vaults/personal/memories/{issue['id']}/links", headers=headers).json()

    assert linked == []


def test_where_finds_matching_and_linked_sources(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)
    table = save(client, headers)
    thread = save(
        client,
        headers,
        title="Discussion about stuck payments",
        body="Thread where support and dev agreed on the fix.",
        location={
            "system": "slack",
            "locator": "#support > 2026-12-20 thread",
            "url": "https://example.slack.com/archives/C1/p1",
        },
    )
    issue = task(client, headers)
    link(client, headers, issue["id"], thread["id"], "discussed_in")
    link(client, headers, issue["id"], table["id"], "documented_in")

    by_text = client.get("/v1/where?topic=order status", headers=headers).json()
    by_task = client.get("/v1/where?topic=refunds stuck&system=slack", headers=headers).json()

    assert by_text[0]["source"]["id"] == table["id"]
    assert by_text[0]["linked"][0]["memory"]["id"] == issue["id"]
    [hit] = by_task
    assert hit["source"]["id"] == thread["id"]
    assert hit["via"]["id"] == issue["id"]


def test_where_only_searches_readable_vaults(client: TestClient, auth: TokenFactory) -> None:
    save(client, auth("vault:work:write", "vault:work:read", "vault:work:review"), vault="work")

    personal_only = client.get("/v1/where?topic=order status", headers=auth(*READ_WRITE))
    other_vault = client.get("/v1/where?topic=order&vault=work", headers=auth(*READ_WRITE))

    assert personal_only.json() == []
    assert other_vault.status_code == 404


def test_role_playbook_comes_first(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)
    save(
        client,
        headers,
        kind="howto",
        title="Support playbook: payment complaints",
        body="Check the task board first, then the orders table, then the checkout logs.",
        tags=["playbook:support"],
        location=None,
    )
    for index in range(3):
        save(client, headers, kind="fact", title=f"Fact {index}", body="Filler.", location=None)

    with_role = client.get("/v1/context?vault=personal&role=support&limit=2", headers=headers)
    without = client.get("/v1/context?vault=personal&limit=2", headers=headers)
    bad_role = client.get("/v1/context?vault=personal&role=Not A Role", headers=headers)

    assert "Support playbook" in with_role.json()["text"]
    assert "Support playbook" not in without.json()["text"]
    assert bad_role.status_code == 422
