"""Personal access tokens (admin only)."""

from uuid import UUID

from fastapi import APIRouter, status

from fallinbrain.api.deps import AccessServiceDep, PrincipalDep
from fallinbrain.api.schemas import CredentialCreate, CredentialOut, IssuedCredentialOut

router = APIRouter(prefix="/credentials", tags=["credentials"])


@router.get("")
def list_credentials(principal: PrincipalDep, access: AccessServiceDep) -> list[CredentialOut]:
    return [CredentialOut.of(credential) for credential in access.list(principal)]


@router.post("", status_code=status.HTTP_201_CREATED)
def issue_credential(
    body: CredentialCreate, principal: PrincipalDep, access: AccessServiceDep
) -> IssuedCredentialOut:
    issued = access.issue(body.name, body.scopes, issued_by=principal)
    return IssuedCredentialOut(
        **CredentialOut.of(issued.credential).model_dump(), token=issued.token
    )


@router.delete("/{credential_id}")
def revoke_credential(
    credential_id: UUID, principal: PrincipalDep, access: AccessServiceDep
) -> CredentialOut:
    return CredentialOut.of(access.revoke(principal, credential_id))
