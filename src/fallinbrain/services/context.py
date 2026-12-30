"""Compact briefings: what an assistant should know when a session starts."""

from collections.abc import Sequence
from dataclasses import dataclass

from fallinbrain.core.errors import NotFoundError
from fallinbrain.domain.access import Principal, VaultAction
from fallinbrain.domain.memory import Memory, MemoryKind, Project, Vault, normalise_git_remote
from fallinbrain.services.memories import MemoryService, SearchRequest
from fallinbrain.services.ports import ProjectRepository, VaultRepository

DEFAULT_CONTEXT_LIMIT = 15
MAX_CONTEXT_LIMIT = 50


@dataclass(frozen=True)
class Briefing:
    """The memories one vault contributes, for one project or for the whole vault."""

    vault: Vault
    project: Project | None
    memories: Sequence[Memory]


@dataclass(frozen=True)
class ContextRequest:
    vault_key: str | None = None
    project_key: str | None = None
    git_remote: str | None = None
    limit: int = DEFAULT_CONTEXT_LIMIT


class ContextService:
    """Builds briefings from active memories only: pending reviews never reach a session."""

    def __init__(
        self, vaults: VaultRepository, projects: ProjectRepository, memories: MemoryService
    ) -> None:
        self._vaults = vaults
        self._projects = projects
        self._memories = memories

    def readable_vaults(self, principal: Principal) -> Sequence[Vault]:
        return [
            vault
            for vault in self._vaults.list(principal.vault_keys())
            if principal.can(vault.key, VaultAction.READ)
        ]

    def get_context(self, principal: Principal, request: ContextRequest) -> Sequence[Briefing]:
        limit = max(1, min(request.limit, MAX_CONTEXT_LIMIT))
        targets = self._targets(principal, request)
        return [
            Briefing(vault, project, self._memories_for(principal, vault, project, limit))
            for vault, project in targets
        ]

    def _targets(
        self, principal: Principal, request: ContextRequest
    ) -> Sequence[tuple[Vault, Project | None]]:
        vaults = self._scoped_vaults(principal, request.vault_key)
        by_id = {vault.id: vault for vault in vaults}
        if request.git_remote:
            remote = normalise_git_remote(request.git_remote)
            projects = self._projects.find_by_remote(list(by_id), remote)
            if projects:
                return [(by_id[project.vault_id], project) for project in projects]
        if request.project_key:
            matches = [
                (vault, project)
                for vault in vaults
                if (project := self._projects.get_by_key(vault.id, request.project_key))
            ]
            if not matches:
                raise NotFoundError(f"Project '{request.project_key}' not found.")
            return matches
        return [(vault, None) for vault in vaults]

    def _scoped_vaults(self, principal: Principal, vault_key: str | None) -> Sequence[Vault]:
        readable = self.readable_vaults(principal)
        if vault_key is None:
            return readable
        chosen = [vault for vault in readable if vault.key == vault_key]
        if not chosen:
            raise NotFoundError(f"Vault '{vault_key}' not found.")
        return chosen

    def _memories_for(
        self, principal: Principal, vault: Vault, project: Project | None, limit: int
    ) -> Sequence[Memory]:
        """Project memories first (most recent), then the vault's preferences."""
        selected: list[Memory] = []
        if project is not None:
            selected.extend(
                self._memories.search(
                    principal, vault.key, SearchRequest(project_key=project.key, limit=limit)
                )
            )
        preferences = self._memories.search(
            principal, vault.key, SearchRequest(kind=MemoryKind.PREFERENCE, limit=limit)
        )
        seen = {memory.id for memory in selected}
        selected.extend(memory for memory in preferences if memory.id not in seen)
        if project is None:
            seen = {memory.id for memory in selected}
            recent = self._memories.search(principal, vault.key, SearchRequest(limit=limit))
            selected.extend(memory for memory in recent if memory.id not in seen)
        return selected[:limit]
