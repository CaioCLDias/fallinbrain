"""Personal access tokens."""

import hashlib
import secrets

TOKEN_PREFIX = "fb_"  # noqa: S105 - a public marker, not a secret
DISPLAY_PREFIX_LENGTH = 8


class Sha256TokenIssuer:
    """:class:`TokenIssuer` for high-entropy random tokens.

    Tokens carry 256 random bits, so a fast unsalted SHA-256 is enough for storage and
    lets the server find a token through a unique index on its hash.
    """

    def new_token(self) -> tuple[str, str]:
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        return token, token[: len(TOKEN_PREFIX) + DISPLAY_PREFIX_LENGTH]

    def hash(self, token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()
