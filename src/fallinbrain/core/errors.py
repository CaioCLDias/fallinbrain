"""Domain errors with stable, machine-readable codes."""

from typing import ClassVar


class DomainError(Exception):
    """Base class for every error the domain raises on purpose.

    Subclasses set ``code`` (stable, part of the public API) and ``http_status``.
    """

    code: ClassVar[str] = "domain_error"
    http_status: ClassVar[int] = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(DomainError):
    """The requested resource does not exist or is not visible to the caller."""

    code = "not_found"
    http_status = 404
