"""Dependency wiring: the only place where concrete implementations are chosen."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from fallinbrain.core.database import get_session_factory
from fallinbrain.core.security import Sha256TokenIssuer
from fallinbrain.domain.access import Principal
from fallinbrain.repositories.access import SqlAlchemyAuditTrail, SqlAlchemyCredentialRepository
from fallinbrain.repositories.memory import (
    SqlAlchemyMemoryRepository,
    SqlAlchemyProjectRepository,
    SqlAlchemyVaultRepository,
)
from fallinbrain.services.access import AccessService
from fallinbrain.services.context import ContextService
from fallinbrain.services.memories import MemoryDependencies, MemoryService
from fallinbrain.services.ports import (
    AuditTrail,
    CredentialRepository,
    MemoryRepository,
    ProjectRepository,
    SystemClock,
    Transaction,
    VaultRepository,
)
from fallinbrain.services.secret_scanner import RegexSecretScanner
from fallinbrain.services.vaults import VaultService

bearer = HTTPBearer(auto_error=False, description="Personal access token (fb_...).")


@dataclass(frozen=True)
class Repositories:
    """Every repository bound to one unit of work (one request)."""

    vaults: VaultRepository
    projects: ProjectRepository
    memories: MemoryRepository
    credentials: CredentialRepository
    audit: AuditTrail
    tx: Transaction


def sqlalchemy_repositories(session: Session) -> Repositories:
    return Repositories(
        vaults=SqlAlchemyVaultRepository(session),
        projects=SqlAlchemyProjectRepository(session),
        memories=SqlAlchemyMemoryRepository(session),
        credentials=SqlAlchemyCredentialRepository(session),
        audit=SqlAlchemyAuditTrail(session),
        tx=session,
    )


RepositoriesFactory = Callable[[], AbstractContextManager[Repositories]]
"""Opens one unit of work. The app holds one in ``app.state.repositories``."""


@contextmanager
def open_sqlalchemy_repositories() -> Iterator[Repositories]:
    with get_session_factory()() as session:
        yield sqlalchemy_repositories(session)


def get_repositories(request: Request) -> Iterator[Repositories]:
    factory: RepositoriesFactory = request.app.state.repositories
    with factory() as repos:
        yield repos


RepositoriesDep = Annotated[Repositories, Depends(get_repositories)]

_clock = SystemClock()
_scanner = RegexSecretScanner()
_tokens = Sha256TokenIssuer()


def access_service(repos: Repositories) -> AccessService:
    return AccessService(repos.credentials, _tokens, repos.audit, _clock, repos.tx)


def vault_service(repos: Repositories) -> VaultService:
    return VaultService(repos.vaults, repos.projects, repos.audit, _clock, repos.tx)


def memory_service(repos: Repositories) -> MemoryService:
    return MemoryService(
        MemoryDependencies(
            vaults=repos.vaults,
            projects=repos.projects,
            memories=repos.memories,
            scanner=_scanner,
            audit=repos.audit,
            clock=_clock,
            tx=repos.tx,
        )
    )


def context_service(repos: Repositories) -> ContextService:
    return ContextService(repos.vaults, repos.projects, memory_service(repos))


def get_access_service(repos: RepositoriesDep) -> AccessService:
    return access_service(repos)


def get_vault_service(repos: RepositoriesDep) -> VaultService:
    return vault_service(repos)


def get_memory_service(repos: RepositoriesDep) -> MemoryService:
    return memory_service(repos)


def get_context_service(repos: RepositoriesDep) -> ContextService:
    return context_service(repos)


def get_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    access: Annotated[AccessService, Depends(get_access_service)],
) -> Principal:
    return access.authenticate(credentials.credentials if credentials else None)


PrincipalDep = Annotated[Principal, Depends(get_principal)]
AccessServiceDep = Annotated[AccessService, Depends(get_access_service)]
VaultServiceDep = Annotated[VaultService, Depends(get_vault_service)]
MemoryServiceDep = Annotated[MemoryService, Depends(get_memory_service)]
ContextServiceDep = Annotated[ContextService, Depends(get_context_service)]
