"""The OAuth consent page: the owner signs in with a personal access token and picks scopes.

The SDK's ``/authorize`` sends the browser here with a one-time ``request`` id. Signing in sets
an HttpOnly, SameSite=Strict cookie whose value only this browser knows, so the approval cannot
be posted from anywhere else, even by someone who learnt the request id.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from fallinbrain.api.consent_page import choose_page, error_page, login_page
from fallinbrain.api.deps import RepositoriesDep, oauth_service
from fallinbrain.core.config import Settings
from fallinbrain.core.errors import AccessDeniedError, OAuthError
from fallinbrain.services.oauth import OAuthService

router = APIRouter(prefix="/oauth/consent", include_in_schema=False)

COOKIE = "fb_consent"
COOKIE_PATH = "/oauth/consent"
COOKIE_MAX_AGE = 600


def get_oauth_service(repos: RepositoriesDep, request: Request) -> OAuthService:
    settings: Settings = request.app.state.settings
    return oauth_service(repos, settings)


OAuthServiceDep = Annotated[OAuthService, Depends(get_oauth_service)]
RequestId = Annotated[str, Form(alias="request", max_length=100)]


def _secure_headers(response: Response, form_target: str | None = None) -> Response:
    # Browsers apply form-action to the redirect after a POST, so the client's origin is
    # allowed as a form target too.
    targets = "'self'" + (f" {form_target}" if form_target else "")
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"form-action {targets}; frame-ancestors 'none'; base-uri 'none'"
    )
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


def _html(content: str, status: int = 200, form_target: str | None = None) -> Response:
    return _secure_headers(HTMLResponse(content, status_code=status), form_target)


def _redirect(url: str) -> Response:
    response = _secure_headers(RedirectResponse(url, status_code=303))
    response.delete_cookie(COOKIE, path=COOKIE_PATH)
    return response


@router.get("")
def consent(
    service: OAuthServiceDep, request_id: Annotated[str, Query(alias="request", max_length=100)]
) -> Response:
    try:
        screen = service.screen(request_id)
    except OAuthError as error:
        return _html(error_page(error.message), 400)
    return _html(login_page(screen, request_id), form_target=service.consent_origin(request_id))


@router.post("/login")
def log_in(
    service: OAuthServiceDep,
    request: Request,
    request_id: RequestId,
    token: Annotated[str, Form(max_length=200)],
) -> Response:
    target = service.consent_origin(request_id)
    try:
        nonce, screen = service.log_in(request_id, token.strip())
    except AccessDeniedError as error:
        try:
            return _html(
                login_page(service.screen(request_id), request_id, error.message), 403, target
            )
        except OAuthError as expired:
            return _html(error_page(expired.message), 400)
    except OAuthError as error:
        return _html(error_page(error.message), 400)
    response = _html(choose_page(screen, request_id), form_target=target)
    settings: Settings = request.app.state.settings
    response.set_cookie(
        COOKIE,
        nonce,
        max_age=COOKIE_MAX_AGE,
        path=COOKIE_PATH,
        secure=settings.public_url.startswith("https://"),
        httponly=True,
        samesite="strict",
    )
    return response


@router.post("/approve")
def approve(
    service: OAuthServiceDep,
    request: Request,
    request_id: RequestId,
    scope: Annotated[list[str] | None, Form(max_length=100)] = None,
) -> Response:
    try:
        url = service.approve(request_id, request.cookies.get(COOKIE), scope or [])
    except OAuthError as error:
        return _html(error_page(error.message), error.http_status)
    return _redirect(url)


@router.post("/deny")
def deny(service: OAuthServiceDep, request_id: RequestId) -> Response:
    try:
        url = service.deny(request_id)
    except OAuthError as error:
        return _html(error_page(error.message), 400)
    return _redirect(url)
