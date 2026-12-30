"""Session briefings for clients that are not MCP, such as the hooks of the CLI."""

from typing import Annotated

from fastapi import APIRouter, Query

from fallinbrain.api.deps import ContextServiceDep, PrincipalDep, VaultServiceDep
from fallinbrain.api.schemas import ContextOut
from fallinbrain.mcp_server.rendering import briefing_views, project_keys, render_memories
from fallinbrain.services.context import DEFAULT_CONTEXT_LIMIT, MAX_CONTEXT_LIMIT, ContextRequest

router = APIRouter(prefix="/context", tags=["context"])

DEFAULT_CONTEXT_CHARS = 8000


@router.get("")
def get_context(
    principal: PrincipalDep,
    context: ContextServiceDep,
    vaults: VaultServiceDep,
    git_remote: Annotated[str | None, Query(max_length=500)] = None,
    vault: Annotated[str | None, Query(max_length=63)] = None,
    project: Annotated[str | None, Query(max_length=63)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_CONTEXT_LIMIT)] = DEFAULT_CONTEXT_LIMIT,
    max_chars: Annotated[int, Query(ge=500, le=40000)] = DEFAULT_CONTEXT_CHARS,
    role: Annotated[
        str | None, Query(max_length=63, description="Agent role whose playbook comes first")
    ] = None,
) -> ContextOut:
    """The same briefing as the MCP ``get_context`` tool, rendered as labelled data."""
    request = ContextRequest(vault, project, git_remote, limit, role)
    briefings = context.get_context(principal, request)
    views = briefing_views(
        briefings, lambda key: project_keys(vaults.list_projects(principal, key))
    )
    return ContextOut(text=render_memories(views, max_chars), memories=len(views))
