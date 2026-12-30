"""Vaults and their projects."""

from fastapi import APIRouter, status

from fallinbrain.api.deps import PrincipalDep, VaultServiceDep
from fallinbrain.api.schemas import ProjectCreate, ProjectOut, VaultCreate, VaultOut, VaultUpdate
from fallinbrain.services.vaults import VaultChanges

router = APIRouter(prefix="/vaults", tags=["vaults"])


@router.get("")
def list_vaults(principal: PrincipalDep, vaults: VaultServiceDep) -> list[VaultOut]:
    return [VaultOut.of(vault) for vault in vaults.list_vaults(principal)]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_vault(body: VaultCreate, principal: PrincipalDep, vaults: VaultServiceDep) -> VaultOut:
    vault = vaults.create_vault(principal, body.key, body.name, body.policy, body.denylist)
    return VaultOut.of(vault)


@router.get("/{vault_key}")
def get_vault(vault_key: str, principal: PrincipalDep, vaults: VaultServiceDep) -> VaultOut:
    return VaultOut.of(vaults.get_vault(principal, vault_key))


@router.patch("/{vault_key}")
def update_vault(
    vault_key: str, body: VaultUpdate, principal: PrincipalDep, vaults: VaultServiceDep
) -> VaultOut:
    changes = VaultChanges(name=body.name, policy=body.policy, denylist=body.denylist)
    return VaultOut.of(vaults.update_vault(principal, vault_key, changes))


@router.get("/{vault_key}/projects")
def list_projects(
    vault_key: str, principal: PrincipalDep, vaults: VaultServiceDep
) -> list[ProjectOut]:
    return [ProjectOut.of(project) for project in vaults.list_projects(principal, vault_key)]


@router.post("/{vault_key}/projects", status_code=status.HTTP_201_CREATED)
def create_project(
    vault_key: str, body: ProjectCreate, principal: PrincipalDep, vaults: VaultServiceDep
) -> ProjectOut:
    project = vaults.create_project(principal, vault_key, body.key, body.name, body.git_remotes)
    return ProjectOut.of(project)
