"""The single error envelope and the exception handlers that produce it."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from provider_mock.models import ControlErrorBody, ErrorBody
from provider_mock.records import RejectionCode
from provider_mock.store import is_busy_error

logger = logging.getLogger("provider_mock")

_CONFLICT_MESSAGES: dict[RejectionCode, str] = {
    "OFFER_CHANGED": "Price, quote revision, or quote validity changed; review the latest offer.",
    "OFFER_UNAVAILABLE": "The offer is no longer available.",
    "IDEMPOTENCY_CONFLICT": "This key was already used with a different request body.",
    "REFERENCE_CONFLICT": "This client reference belongs to an existing booking request.",
}


class ApiError(Exception):
    """An error that is answered with the envelope ``{code, message, requestId, details?}``."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        headers: Mapping[str, str] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = dict(headers or {})
        self.details = details


def bad_request(message: str, details: dict[str, Any] | None = None) -> ApiError:
    return ApiError(400, "BAD_REQUEST", message, details=details)


def unauthorized() -> ApiError:
    return ApiError(
        401,
        "UNAUTHORIZED",
        "The provider token is missing or invalid.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def not_found() -> ApiError:
    return ApiError(
        404, "NOT_FOUND", "No visible record exists for the supplied identifier at lookup time."
    )


def conflict(code: RejectionCode) -> ApiError:
    return ApiError(409, code, _CONFLICT_MESSAGES[code])


def rate_limited(retry_after: int, details: dict[str, Any] | None = None) -> ApiError:
    return ApiError(
        429,
        "RATE_LIMITED",
        "The provider rate limit was reached.",
        headers={"Retry-After": str(max(1, retry_after))},
        details=details,
    )


def unavailable(details: dict[str, Any] | None = None) -> ApiError:
    return ApiError(
        503,
        "PROVIDER_UNAVAILABLE",
        "The requested provider operation is temporarily unavailable.",
        details=details,
    )


def request_id_of(request: Request) -> str:
    """The unique identifier of this request, created on first use."""
    existing: str | None = getattr(request.state, "request_id", None)
    if existing is None:
        existing = f"req-{uuid.uuid4().hex}"
        request.state.request_id = existing
    return existing


def json_response(
    model: BaseModel, status: int = 200, headers: Mapping[str, str] | None = None
) -> Response:
    """Serialize a response model explicitly; handlers never return bare dicts."""
    return Response(
        content=model.model_dump_json(),
        status_code=status,
        media_type="application/json",
        headers=dict(headers) if headers else None,
    )


def error_response(request: Request, exc: ApiError, *, contract: bool) -> Response:
    """Build the envelope for ``exc`` and log it with its request id."""
    request_id = request_id_of(request)
    logger.info(
        "error response request_id=%s method=%s path=%s status=%d code=%s message=%s",
        request_id,
        request.method,
        request.url.path,
        exc.status,
        exc.code,
        exc.message,
    )
    body: BaseModel
    if contract:
        # ErrorBody only admits the contract's error codes, so a wrong code fails loudly here.
        body = ErrorBody.model_validate(
            {
                "code": exc.code,
                "message": exc.message,
                "requestId": request_id,
                "details": exc.details,
            }
        )
    else:
        body = ControlErrorBody(
            code=exc.code, message=exc.message, request_id=request_id, details=exc.details
        )
    return json_response(body, exc.status, exc.headers)


def install_error_handlers(app: FastAPI, *, contract: bool) -> None:
    """Replace every default error body (404, 405, 422, 500) with the envelope."""

    async def handle_api_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, ApiError)
        return error_response(request, exc, contract=contract)

    async def handle_http_exception(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, StarletteHTTPException)
        if exc.status_code == 404:
            error = not_found()
        elif exc.status_code >= 500:
            error = unavailable()
        else:
            # 405 and other framework-level client errors; the contract has no closer code.
            error = ApiError(exc.status_code, "BAD_REQUEST", str(exc.detail))
        error.headers.update(exc.headers or {})
        return error_response(request, error, contract=contract)

    async def handle_validation_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, RequestValidationError)
        details = {
            "errors": [
                {"path": ".".join(str(part) for part in error["loc"]), "message": error["msg"]}
                for error in exc.errors()
            ]
        }
        error = bad_request("Invalid request parameters or body.", details)
        return error_response(request, error, contract=contract)

    async def handle_sqlite_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, sqlite3.OperationalError)
        if is_busy_error(exc):
            # The write lock could not be taken in time; the transaction wrote nothing.
            logger.warning("database busy request_id=%s", request_id_of(request))
            return error_response(request, unavailable(), contract=contract)
        return await handle_unexpected(request, exc)

    async def handle_unexpected(request: Request, exc: Exception) -> Response:
        request_id = request_id_of(request)
        logger.error("unhandled error request_id=%s", request_id, exc_info=exc)
        error = ApiError(500, "PROVIDER_UNAVAILABLE", "The mock failed unexpectedly.")
        return error_response(request, error, contract=contract)

    app.add_exception_handler(ApiError, handle_api_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(sqlite3.OperationalError, handle_sqlite_error)
    app.add_exception_handler(Exception, handle_unexpected)
