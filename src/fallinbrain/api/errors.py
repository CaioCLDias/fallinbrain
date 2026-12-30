"""Translate errors into ``{"error": {"code", "message"}}`` responses."""

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from fallinbrain.core.errors import DomainError, UnauthenticatedError


def _error(status_code: int, code: str, message: str, **extra: object) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder({"error": {"code": code, "message": message, **extra}}),
        headers={"WWW-Authenticate": "Bearer"} if code == UnauthenticatedError.code else None,
    )


async def domain_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, DomainError):  # pragma: no cover - registered for DomainError only
        raise exc
    return _error(exc.http_status, exc.code, exc.message)


async def validation_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):  # pragma: no cover
        raise exc
    # Echo field locations and messages, never the submitted values: they may hold secrets.
    details = [{"loc": list(error["loc"]), "msg": error["msg"]} for error in exc.errors()]
    return _error(422, "validation_error", "The request is not valid.", details=details)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
