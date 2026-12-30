"""Domain errors with stable, machine-readable codes.

Codes are part of the public API (REST and MCP): never rename one.
"""

from typing import ClassVar


class DomainError(Exception):
    """Base class for every error the domain raises on purpose."""

    code: ClassVar[str] = "domain_error"
    http_status: ClassVar[int] = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class UnauthenticatedError(DomainError):
    """No credential, or one that is unknown or revoked."""

    code = "unauthenticated"
    http_status = 401


class ForbiddenError(DomainError):
    """The credential is valid but lacks the scope for this action."""

    code = "forbidden"
    http_status = 403


class NotFoundError(DomainError):
    """The resource does not exist or is outside the credential's vaults."""

    code = "not_found"
    http_status = 404


class VaultExistsError(DomainError):
    code = "vault_exists"
    http_status = 409


class ProjectExistsError(DomainError):
    code = "project_exists"
    http_status = 409


class MemoryForgottenError(DomainError):
    """A forgotten memory cannot be changed or accepted."""

    code = "memory_forgotten"
    http_status = 409


class MemoryNotPendingError(DomainError):
    """Only memories waiting for review can be accepted."""

    code = "memory_not_pending"
    http_status = 409


class InvalidInputError(DomainError):
    """Input that breaks a domain rule (key format, sizes, unknown scope...)."""

    code = "invalid_input"
    http_status = 422


class SecretDetectedError(DomainError):
    """The content looks like it contains a credential. The whole write is rejected."""

    code = "secret_detected"
    http_status = 422


class DenylistedTermError(DomainError):
    """The content mentions a term the vault forbids (client names, internal hosts...)."""

    code = "denylisted_term"
    http_status = 422


class OAuthError(DomainError):
    """An OAuth request that cannot go on. ``code`` is the RFC 6749 error code."""

    code = "invalid_request"
    http_status = 400


class InvalidRedirectUriError(OAuthError):
    code = "invalid_redirect_uri"


class InvalidGrantError(OAuthError):
    """Unknown, expired, used or revoked code, refresh token or authorization request."""

    code = "invalid_grant"


class InvalidTargetError(OAuthError):
    """The token was requested for a resource other than this server's MCP endpoint."""

    code = "invalid_target"


class AccessDeniedError(OAuthError):
    """The owner could not be authenticated on the consent page, or chose nothing."""

    code = "access_denied"
    http_status = 403
