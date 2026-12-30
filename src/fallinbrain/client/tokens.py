"""Per-vault tokens in the OS keychain (Windows Credential Manager, macOS Keychain,
Secret Service on Linux). They never touch the config file or the logs."""

import contextlib
from typing import Protocol

import keyring
import keyring.errors

SERVICE = "fallinbrain"


class TokenStore(Protocol):
    def get(self, server: str, vault: str) -> str | None: ...
    def set(self, server: str, vault: str, token: str) -> None: ...
    def delete(self, server: str, vault: str) -> None: ...


def _account(server: str, vault: str) -> str:
    return f"{server.rstrip('/')}|{vault}"


class KeyringTokenStore:
    def get(self, server: str, vault: str) -> str | None:
        return keyring.get_password(SERVICE, _account(server, vault))

    def set(self, server: str, vault: str, token: str) -> None:
        keyring.set_password(SERVICE, _account(server, vault), token)

    def delete(self, server: str, vault: str) -> None:
        with contextlib.suppress(keyring.errors.PasswordDeleteError):
            keyring.delete_password(SERVICE, _account(server, vault))
