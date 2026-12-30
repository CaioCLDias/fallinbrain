import httpx2
import keyring
import pytest
from keyring.backend import KeyringBackend

from fallinbrain.client.api import BrainClient, RejectedError, ServerUnavailableError
from fallinbrain.client.tokens import KeyringTokenStore


def _client(handler: httpx2.MockTransport) -> BrainClient:
    return BrainClient("http://brain", "fb_x", transport=handler)


def test_connection_errors_and_5xx_mean_retry_later() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(ServerUnavailableError, match="ConnectError"):
        _client(httpx2.MockTransport(refuse)).list_vaults()
    failing = httpx2.MockTransport(lambda _request: httpx2.Response(503))
    with pytest.raises(ServerUnavailableError, match="503"):
        _client(failing).list_vaults()


def test_4xx_is_a_rejection_with_its_code() -> None:
    body = {"error": {"code": "secret_detected", "message": "Rejected."}}
    rejecting = httpx2.MockTransport(lambda _request: httpx2.Response(422, json=body))
    with pytest.raises(RejectedError) as caught:
        _client(rejecting).list_vaults()
    assert (caught.value.code, caught.value.message) == ("secret_detected", "Rejected.")

    plain = httpx2.MockTransport(lambda _request: httpx2.Response(404, text="nope"))
    with pytest.raises(RejectedError, match="http_404"):
        _client(plain).list_vaults()


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.values:
            raise keyring.errors.PasswordDeleteError(username)
        del self.values[(service, username)]


def test_keyring_token_store(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = MemoryKeyring()
    previous = keyring.get_keyring()
    keyring.set_keyring(backend)
    try:
        store = KeyringTokenStore()
        store.set("http://brain/", "personal", "fb_secret_value")
        assert backend.values == {("fallinbrain", "http://brain|personal"): "fb_secret_value"}
        assert store.get("http://brain", "personal") == "fb_secret_value"
        store.delete("http://brain", "personal")
        store.delete("http://brain", "personal")  # deleting twice is fine
        assert store.get("http://brain", "personal") is None
    finally:
        keyring.set_keyring(previous)
