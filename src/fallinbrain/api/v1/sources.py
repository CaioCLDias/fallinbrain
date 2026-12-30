"""The source map: links between memories, and where to look for something."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from fallinbrain.api.deps import PrincipalDep, SourceMapServiceDep, VaultServiceDep
from fallinbrain.api.schemas import LinkCreate, LinkedMemoryOut, LinkOut, SourceHitOut
from fallinbrain.domain.access import Principal
from fallinbrain.services.sources import MAX_WHERE_RESULTS, WhereRequest
from fallinbrain.services.vaults import VaultService

router = APIRouter(tags=["source map"])


def _project_keys(vaults: VaultService, principal: Principal, vault_key: str) -> dict[int, str]:
    return {project.id: project.key for project in vaults.list_projects(principal, vault_key)}


@router.post("/vaults/{vault_key}/memories/{memory_id}/links", status_code=status.HTTP_201_CREATED)
def link_memories(
    vault_key: str,
    memory_id: UUID,
    body: LinkCreate,
    principal: PrincipalDep,
    sources: SourceMapServiceDep,
) -> LinkOut:
    """Link this memory to another of the same vault (``memory <relation> to``)."""
    link = sources.link(principal, vault_key, memory_id, body.to, body.relation)
    return LinkOut(
        id=link.id,
        vault=vault_key,
        from_id=link.from_id,
        to_id=link.to_id,
        relation=link.relation,
        created_at=link.created_at,
    )


@router.get("/vaults/{vault_key}/memories/{memory_id}/links")
def list_links(
    vault_key: str,
    memory_id: UUID,
    principal: PrincipalDep,
    sources: SourceMapServiceDep,
    vaults: VaultServiceDep,
) -> list[LinkedMemoryOut]:
    """Active memories linked to this one, in either direction."""
    linked = sources.links_of(principal, vault_key, memory_id)
    keys = _project_keys(vaults, principal, vault_key)
    return [LinkedMemoryOut.of(item, vault_key, keys) for item in linked]


@router.delete("/vaults/{vault_key}/links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
def unlink(
    vault_key: str, link_id: UUID, principal: PrincipalDep, sources: SourceMapServiceDep
) -> Response:
    sources.unlink(principal, vault_key, link_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/where")
def where_is(
    principal: PrincipalDep,
    sources: SourceMapServiceDep,
    vaults: VaultServiceDep,
    topic: Annotated[str, Query(min_length=1, max_length=500)],
    vault: Annotated[str | None, Query(max_length=63)] = None,
    system: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_WHERE_RESULTS)] = 10,
) -> list[SourceHitOut]:
    """Where to look for a topic: matching sources, then sources linked to matching memories."""
    hits = sources.where_is(principal, WhereRequest(topic, vault, system, limit))
    keys: dict[str, dict[int, str]] = {}
    out: list[SourceHitOut] = []
    for hit in hits:
        if hit.vault.key not in keys:
            keys[hit.vault.key] = _project_keys(vaults, principal, hit.vault.key)
        out.append(SourceHitOut.of(hit, keys[hit.vault.key]))
    return out
