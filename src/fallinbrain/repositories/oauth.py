"""SQLAlchemy repository for OAuth clients, authorizations and tokens."""

from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from fallinbrain.domain.oauth import AuthorizationRequest, PendingAuthorization, StoredToken
from fallinbrain.models import OAuthAuthorizationRow, OAuthClientRow, OAuthTokenRow


def _pending(row: OAuthAuthorizationRow) -> PendingAuthorization:
    return PendingAuthorization(
        request_hash=row.request_hash,
        request=AuthorizationRequest(
            client_id=row.client_id,
            client_name=row.client_name,
            redirect_uri=row.redirect_uri,
            redirect_uri_explicit=row.redirect_uri_explicit,
            code_challenge=row.code_challenge,
            state=row.state,
            resource=row.resource,
        ),
        expires_at=row.expires_at,
        approver_id=row.approver_id,
        offered_scopes=frozenset(row.offered_scopes),
        nonce_hash=row.nonce_hash,
        grant_id=row.grant_id,
        code_hash=row.code_hash,
        code_expires_at=row.code_expires_at,
        used_at=row.used_at,
    )


def _token(row: OAuthTokenRow) -> StoredToken:
    return StoredToken(
        token_hash=row.token_hash,
        kind=row.kind,
        grant_id=row.grant_id,
        client_id=row.client_id,
        scopes=frozenset(row.scopes),
        resource=row.resource,
        expires_at=row.expires_at,
        rotated_at=row.rotated_at,
    )


class SqlAlchemyOAuthRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_client(self, client_id: str) -> dict[str, object] | None:
        row = self._session.get(OAuthClientRow, client_id)
        return dict(row.info) if row else None

    def add_client(self, client_id: str, info: dict[str, object]) -> None:
        self._session.add(OAuthClientRow(client_id=client_id, info=info))
        self._session.flush()

    def count_clients(self) -> int:
        return self._session.scalar(select(func.count()).select_from(OAuthClientRow)) or 0

    def add_pending(self, pending: PendingAuthorization) -> None:
        row = OAuthAuthorizationRow(request_hash=pending.request_hash)
        self._apply(row, pending)
        self._session.add(row)
        self._session.flush()

    def get_pending(self, request_hash: str) -> PendingAuthorization | None:
        row = self._session.get(OAuthAuthorizationRow, request_hash)
        return _pending(row) if row else None

    def get_pending_by_code(self, code_hash: str) -> PendingAuthorization | None:
        row = self._session.scalar(
            select(OAuthAuthorizationRow).where(OAuthAuthorizationRow.code_hash == code_hash)
        )
        return _pending(row) if row else None

    def save_pending(self, pending: PendingAuthorization) -> None:
        self._apply(self._session.get_one(OAuthAuthorizationRow, pending.request_hash), pending)
        self._session.flush()

    def mark_code_used(self, code_hash: str, at: datetime) -> bool:
        result = self._session.execute(
            update(OAuthAuthorizationRow)
            .where(OAuthAuthorizationRow.code_hash == code_hash)
            .where(OAuthAuthorizationRow.used_at.is_(None))
            .values(used_at=at)
        )
        return bool(getattr(result, "rowcount", 0))

    def add_token(self, token: StoredToken) -> None:
        self._session.add(
            OAuthTokenRow(
                token_hash=token.token_hash,
                kind=token.kind,
                grant_id=token.grant_id,
                client_id=token.client_id,
                scopes=sorted(token.scopes),
                resource=token.resource,
                expires_at=token.expires_at,
                rotated_at=token.rotated_at,
            )
        )
        self._session.flush()

    def get_token(self, token_hash: str) -> StoredToken | None:
        row = self._session.get(OAuthTokenRow, token_hash)
        return _token(row) if row else None

    def mark_rotated(self, token_hash: str, at: datetime) -> bool:
        result = self._session.execute(
            update(OAuthTokenRow)
            .where(OAuthTokenRow.token_hash == token_hash)
            .where(OAuthTokenRow.rotated_at.is_(None))
            .values(rotated_at=at)
        )
        return bool(getattr(result, "rowcount", 0))

    def delete_expired(self, before: datetime) -> int:
        tokens = self._session.execute(
            delete(OAuthTokenRow).where(OAuthTokenRow.expires_at < before)
        )
        requests = self._session.execute(
            delete(OAuthAuthorizationRow).where(OAuthAuthorizationRow.expires_at < before)
        )
        return int(getattr(tokens, "rowcount", 0)) + int(getattr(requests, "rowcount", 0))

    @staticmethod
    def _apply(row: OAuthAuthorizationRow, pending: PendingAuthorization) -> None:
        request = pending.request
        row.client_id = request.client_id
        row.client_name = request.client_name
        row.redirect_uri = request.redirect_uri
        row.redirect_uri_explicit = request.redirect_uri_explicit
        row.code_challenge = request.code_challenge
        row.state = request.state
        row.resource = request.resource
        row.expires_at = pending.expires_at
        row.approver_id = pending.approver_id
        row.offered_scopes = sorted(pending.offered_scopes)
        row.nonce_hash = pending.nonce_hash
        row.grant_id = pending.grant_id
        row.code_hash = pending.code_hash
        row.code_expires_at = pending.code_expires_at
        row.used_at = pending.used_at
