"""Memories inside a vault."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from fallinbrain.api.deps import MemoryServiceDep, PrincipalDep, VaultServiceDep
from fallinbrain.api.schemas import MemoryCreate, MemoryOut, MemoryUpdate, SavedMemoryOut
from fallinbrain.domain.access import Principal
from fallinbrain.domain.memory import Memory, MemoryContent, MemoryKind, MemorySource, MemoryStatus
from fallinbrain.services.memories import (
    MAX_PAGE_SIZE,
    MemoryChanges,
    SaveOutcome,
    SearchRequest,
)
from fallinbrain.services.vaults import VaultService

router = APIRouter(prefix="/vaults/{vault_key}/memories", tags=["memories"])


def _out(
    memories: list[Memory], vault_key: str, principal: Principal, vaults: VaultService
) -> list[MemoryOut]:
    project_keys = {
        project.id: project.key for project in vaults.list_projects(principal, vault_key)
    }
    return [MemoryOut.of(memory, vault_key, project_keys) for memory in memories]


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "Duplicate: the vault already holds this memory"}},
)
def save_memory(
    vault_key: str,
    body: MemoryCreate,
    response: Response,
    principal: PrincipalDep,
    memories: MemoryServiceDep,
    vaults: VaultServiceDep,
) -> SavedMemoryOut:
    result = memories.save(
        principal,
        vault_key,
        MemoryContent(
            body.kind,
            body.title,
            body.body,
            tuple(body.tags),
            body.location.to_domain() if body.location else None,
        ),
        MemorySource(body.source.client, body.source.session_hash, body.source.captured_at),
        project_key=body.project,
        git_remote=body.git_remote,
    )
    if result.outcome is SaveOutcome.DUPLICATE:
        response.status_code = status.HTTP_200_OK
    out = _out([result.memory], vault_key, principal, vaults)[0]
    return SavedMemoryOut(
        **out.model_dump(),
        outcome=result.outcome,
        related=result.related.id if result.related else None,
    )


@router.get("")
def search_memories(
    vault_key: str,
    principal: PrincipalDep,
    memories: MemoryServiceDep,
    vaults: VaultServiceDep,
    q: Annotated[str | None, Query(max_length=500, description="Full-text query")] = None,
    project: Annotated[str | None, Query(max_length=63)] = None,
    kind: MemoryKind | None = None,
    system: Annotated[
        str | None, Query(max_length=40, description="Sources in this system")
    ] = None,
    tag: Annotated[str | None, Query(max_length=50)] = None,
    status_: Annotated[list[MemoryStatus] | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[MemoryOut]:
    request = SearchRequest(
        text=q,
        project_key=project,
        kind=kind,
        system=system,
        tag=tag,
        statuses=tuple(status_) if status_ else (MemoryStatus.ACTIVE,),
        limit=limit,
        offset=offset,
    )
    return _out(list(memories.search(principal, vault_key, request)), vault_key, principal, vaults)


@router.get("/{memory_id}")
def get_memory(
    vault_key: str,
    memory_id: UUID,
    principal: PrincipalDep,
    memories: MemoryServiceDep,
    vaults: VaultServiceDep,
) -> MemoryOut:
    return _out([memories.get(principal, vault_key, memory_id)], vault_key, principal, vaults)[0]


@router.patch("/{memory_id}")
def update_memory(
    vault_key: str,
    memory_id: UUID,
    body: MemoryUpdate,
    principal: PrincipalDep,
    memories: MemoryServiceDep,
    vaults: VaultServiceDep,
) -> MemoryOut:
    changes = MemoryChanges(
        kind=body.kind,
        title=body.title,
        body=body.body,
        tags=body.tags,
        location=body.location.to_domain() if body.location else None,
        project_key=body.project or None,
        clear_project=body.project == "",
    )
    memory = memories.update(principal, vault_key, memory_id, changes)
    return _out([memory], vault_key, principal, vaults)[0]


@router.post("/{memory_id}/accept")
def accept_memory(
    vault_key: str,
    memory_id: UUID,
    principal: PrincipalDep,
    memories: MemoryServiceDep,
    vaults: VaultServiceDep,
) -> MemoryOut:
    memory = memories.accept(principal, vault_key, memory_id)
    return _out([memory], vault_key, principal, vaults)[0]


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
def forget_memory(
    vault_key: str, memory_id: UUID, principal: PrincipalDep, memories: MemoryServiceDep
) -> Response:
    memories.forget(principal, vault_key, memory_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
