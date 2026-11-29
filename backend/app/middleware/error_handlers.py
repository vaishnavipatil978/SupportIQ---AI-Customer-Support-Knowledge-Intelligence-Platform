"""Central exception handling. Every error response has the same envelope:

    {"error": {"code": ..., "message": ..., "request_id": ..., "details": [...]?}}

Stack traces are logged server-side only and never returned to clients.
"""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.exceptions import AppError
from app.core.metrics import HTTP_ERRORS_TOTAL

logger = logging.getLogger("app.errors")

_HTTP_STATUS_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
}


def _request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", None) or "unknown")


def _envelope(
    request: Request,
    code: str,
    message: str,
    details: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": code,
        "message": message,
        "request_id": _request_id(request),
    }
    if details:
        error["details"] = details
    return {"error": error}


def _respond(request: Request, status_code: int, body: dict[str, Any]) -> JSONResponse:
    request.state.error_code = body["error"]["code"]
    HTTP_ERRORS_TOTAL.labels(code=body["error"]["code"]).inc()
    return JSONResponse(
        status_code=status_code,
        content=body,
        headers={"X-Request-ID": body["error"]["request_id"]},
    )


async def app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    if exc.status_code >= 500:
        logger.error("application error", extra={"fields": {"error_code": exc.code}}, exc_info=exc)
    body = _envelope(request, exc.code, exc.message, exc.details)
    return _respond(request, exc.status_code, body)


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # Input values are deliberately not echoed back (avoids reflecting sensitive data).
    details = [
        {
            "field": ".".join(str(part) for part in err["loc"] if part not in ("body", "query", "path")),
            "message": err["msg"],
        }
        for err in exc.errors()
    ]
    body = _envelope(request, "VALIDATION_ERROR", "Request validation failed", details)
    return _respond(request, 422, body)


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code = _HTTP_STATUS_CODES.get(exc.status_code, "HTTP_ERROR")
    message = exc.detail if isinstance(exc.detail, str) else "The request could not be completed"
    body = _envelope(request, code, message)
    return _respond(request, exc.status_code, body)


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(
        "unhandled exception",
        extra={"fields": {"exception_type": type(exc).__name__}},
        exc_info=exc,
    )
    body = _envelope(request, "INTERNAL_ERROR", "An unexpected error occurred")
    return _respond(request, 500, body)


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
