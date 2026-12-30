"""SQLAlchemy repositories for credentials and the audit trail."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from fallinbrain.domain.access import AuditEvent, Credential
from fallinbrain.models import AuditEventRow, CredentialRow


def _credential(row: CredentialRow) -> Credential:
    return Credential(
        id=row.id,
        name=row.name,
        token_prefix=row.token_prefix,
        scopes=frozenset(row.scopes),
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        revoked_at=row.revoked_at,
    )


class SqlAlchemyCredentialRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list(self) -> Sequence[Credential]:
        rows = self._session.scalars(select(CredentialRow).order_by(CredentialRow.created_at))
        return [_credential(row) for row in rows]

    def get(self, credential_id: UUID) -> Credential | None:
        row = self._session.get(CredentialRow, credential_id)
        return _credential(row) if row else None

    def get_by_token_hash(self, token_hash: str) -> Credential | None:
        row = self._session.scalar(
            select(CredentialRow).where(CredentialRow.token_hash == token_hash)
        )
        return _credential(row) if row else None

    def add(
        self, name: str, token_prefix: str, token_hash: str, scopes: frozenset[str]
    ) -> Credential:
        row = CredentialRow(
            name=name, token_prefix=token_prefix, token_hash=token_hash, scopes=sorted(scopes)
        )
        self._session.add(row)
        self._session.flush()
        self._session.refresh(row)
        return _credential(row)

    def touch(self, credential_id: UUID, at: datetime) -> None:
        self._session.execute(
            update(CredentialRow).where(CredentialRow.id == credential_id).values(last_used_at=at)
        )

    def revoke(self, credential_id: UUID, at: datetime) -> Credential:
        row = self._session.get_one(CredentialRow, credential_id)
        row.revoked_at = at
        self._session.flush()
        return _credential(row)


class SqlAlchemyAuditTrail:
    def __init__(self, session: Session) -> None:
        self._session = session

    def record(self, event: AuditEvent) -> None:
        self._session.add(
            AuditEventRow(
                credential_id=event.credential_id,
                action=event.action,
                vault_id=event.vault_id,
                memory_id=event.memory_id,
                target_id=event.target_id,
                at=event.at,
            )
        )
        self._session.flush()
