"""Dependency wiring: the only place where concrete implementations are chosen."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from fallinbrain.core.config import Settings, get_settings
from fallinbrain.core.database import get_session_factory
from fallinbrain.core.security import Sha256TokenIssuer
from fallinbrain.domain.access import Principal
from fallinbrain.embeddings import get_embedder
from fallinbrain.repositories.access import SqlAlchemyAuditTrail, SqlAlchemyCredentialRepository
from fallinbrain.repositories.memory import (
    SqlAlchemyLinkRepository,
    SqlAlchemyMemoryRepository,
    SqlAlchemyProjectRepository,
    SqlAlchemyVaultRepository,
)
from fallinbrain.repositories.oauth import SqlAlchemyOAuthRepository
from fallinbrain.services.access import AccessService
from fallinbrain.services.context import ContextService
from fallinbrain.services.memories import DedupePolicy, MemoryDependencies, MemoryService
from fallinbrain.services.oauth import OAuthDependencies, OAuthPolicy, OAuthService
from fallinbrain.services.ports import (
    AuditTrail,
    CredentialRepository,
    Embedder,
    LinkRepository,
    MemoryRepository,
    OAuthRepository,
    ProjectRepository,
    SystemClock,
    Transaction,
    VaultRepository,
)
from fallinbrain.services.secret_scanner import RegexSecretScanner
from fallinbrain.services.sources import SourceMapDependencies, SourceMapService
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
    oauth: OAuthRepository
    links: LinkRepository
    embedder: Embedder | None = None
    """Process-wide, not per request, but carried here so tests can swap it."""
    dedupe: DedupePolicy = field(default_factory=DedupePolicy)


def sqlalchemy_repositories(
    session: Session, embedder: Embedder | None = None, dedupe: DedupePolicy | None = None
) -> Repositories:
    return Repositories(
        vaults=SqlAlchemyVaultRepository(session),
        projects=SqlAlchemyProjectRepository(session),
        memories=SqlAlchemyMemoryRepository(session),
        credentials=SqlAlchemyCredentialRepository(session),
        audit=SqlAlchemyAuditTrail(session),
        tx=session,
        oauth=SqlAlchemyOAuthRepository(session),
        links=SqlAlchemyLinkRepository(session),
        embedder=embedder,
        dedupe=dedupe or DedupePolicy(),
    )


RepositoriesFactory = Callable[[], AbstractContextManager[Repositories]]
"""Opens one unit of work. The app holds one in ``app.state.repositories``."""


@contextmanager
def open_sqlalchemy_repositories() -> Iterator[Repositories]:
    settings = get_settings()
    dedupe = DedupePolicy(settings.dedupe_duplicate, settings.dedupe_supersede)
    with get_session_factory()() as session:
        yield sqlalchemy_repositories(session, get_embedder(), dedupe)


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
            links=repos.links,
            embedder=repos.embedder,
            dedupe=repos.dedupe,
        )
    )


def source_map_service(repos: Repositories) -> SourceMapService:
    return SourceMapService(
        SourceMapDependencies(
            vaults=repos.vaults,
            memories=repos.memories,
            links=repos.links,
            audit=repos.audit,
            clock=_clock,
            tx=repos.tx,
            memory_service=memory_service(repos),
        )
    )


def oauth_policy(settings: Settings) -> OAuthPolicy:
    origin = settings.public_url.rstrip("/")
    hosts = frozenset(
        host.strip().lower() for host in settings.oauth_redirect_hosts.split(",") if host.strip()
    )
    return OAuthPolicy(
        resource_url=f"{origin}/mcp", consent_url=f"{origin}/oauth/consent", redirect_hosts=hosts
    )


def oauth_service(repos: Repositories, settings: Settings) -> OAuthService:
    return OAuthService(
        OAuthDependencies(
            oauth=repos.oauth,
            credentials=repos.credentials,
            tokens=_tokens,
            audit=repos.audit,
            clock=_clock,
            tx=repos.tx,
            policy=oauth_policy(settings),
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


def get_source_map_service(repos: RepositoriesDep) -> SourceMapService:
    return source_map_service(repos)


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
SourceMapServiceDep = Annotated[SourceMapService, Depends(get_source_map_service)]
