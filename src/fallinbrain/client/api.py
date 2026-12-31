"""Thin HTTP client for the server's REST API."""

from dataclasses import dataclass
from typing import Any

import httpx2

from fallinbrain.client.candidates import Candidate, location_json

DEFAULT_TIMEOUT_SECONDS = 10.0
CLIENT_ERROR = 400
SERVER_ERROR = 500


class ServerUnavailableError(Exception):
    """The server could not be reached or failed: the caller should retry later."""


class RejectedError(Exception):
    """The server refused the request on purpose; retrying the same request will not help."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SourceInfo:
    client: str
    session_hash: str | None
    captured_at: str | None


class BrainClient:
    def __init__(
        self,
        server: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._http = httpx2.Client(
            base_url=server.rstrip("/"),
            headers={"Authorization": f"Bearer {token}", "User-Agent": "fallinbrain-client"},
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "BrainClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:  # noqa: ANN401
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx2.HTTPError as error:
            raise ServerUnavailableError(type(error).__name__) from error
        if response.status_code >= SERVER_ERROR:
            raise ServerUnavailableError(f"HTTP {response.status_code}")
        if response.status_code >= CLIENT_ERROR:
            code, message = _error_of(response)
            raise RejectedError(code, message)
        return response.json() if response.content else None

    def list_vaults(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = self._request("GET", "/v1/vaults")
        return result

    def list_projects(self, vault: str) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = self._request("GET", f"/v1/vaults/{vault}/projects")
        return result

    def create_project(
        self, vault: str, key: str, name: str, git_remotes: list[str]
    ) -> dict[str, Any]:
        body = {"key": key, "name": name, "git_remotes": git_remotes}
        result: dict[str, Any] = self._request("POST", f"/v1/vaults/{vault}/projects", json=body)
        return result

    def context(
        self, vault: str, git_remote: str | None, max_chars: int, role: str | None = None
    ) -> tuple[str, int]:
        params: dict[str, str | int] = {"vault": vault, "max_chars": max_chars}
        if git_remote:
            params["git_remote"] = git_remote
        if role:
            params["role"] = role
        result = self._request("GET", "/v1/context", params=params)
        return str(result["text"]), int(result["memories"])

    def save(
        self, vault: str, candidate: Candidate, source: SourceInfo, git_remote: str | None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "kind": candidate.kind,
            "title": candidate.title,
            "body": candidate.body,
            "tags": list(candidate.tags),
            "source": {
                "client": source.client,
                "session_hash": source.session_hash,
                "captured_at": source.captured_at,
            },
        }
        if candidate.location:
            body["location"] = location_json(candidate.location)
        if git_remote:
            body["git_remote"] = git_remote
        result: dict[str, Any] = self._request("POST", f"/v1/vaults/{vault}/memories", json=body)
        return result

    def pending(self, vault: str, limit: int = 50) -> list[dict[str, Any]]:
        params = {"status": "pending_review", "limit": limit}
        result: list[dict[str, Any]] = self._request(
            "GET", f"/v1/vaults/{vault}/memories", params=params
        )
        return result

    def accept(self, vault: str, memory_id: str) -> None:
        self._request("POST", f"/v1/vaults/{vault}/memories/{memory_id}/accept")

    def forget(self, vault: str, memory_id: str) -> None:
        self._request("DELETE", f"/v1/vaults/{vault}/memories/{memory_id}")


def _error_of(response: httpx2.Response) -> tuple[str, str]:
    try:
        error = response.json()["error"]
        return str(error["code"]), str(error["message"])
    except (ValueError, KeyError, TypeError):
        return f"http_{response.status_code}", response.reason_phrase
