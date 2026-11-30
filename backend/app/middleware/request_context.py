"""Request correlation, access logging and metrics.

Implemented as pure ASGI middleware rather than `BaseHTTPMiddleware`, which
buffers response bodies and interferes with Server-Sent Events streaming.
"""

import logging
import re
import time
from typing import Any
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import request_id_var
from app.core.metrics import HTTP_REQUEST_DURATION, HTTP_REQUESTS_TOTAL

access_log = logging.getLogger("app.access")

# Client-supplied request ids are only trusted if they look like an id. This prevents
# log injection (newlines, ANSI codes) and oversized values.
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


class RequestContextMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        header_name: str = "X-Request-ID",
    ) -> None:
        self.app = app
        self.header_name = header_name

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(self.header_name)
        request_id = incoming if incoming and _VALID_REQUEST_ID.match(incoming) else uuid4().hex

        # Expose the id on scope state so exception handlers (which run outside this
        # middleware's context) can still read it.
        state: dict[str, Any] = scope.setdefault("state", {})
        state["request_id"] = request_id

        rid_token = request_id_var.set(request_id)
        status_code = 500
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)[self.header_name] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - started
            route = _route_template(scope)
            method = scope.get("method", "GET")
            HTTP_REQUESTS_TOTAL.labels(method=method, route=route, status=str(status_code)).inc()
            HTTP_REQUEST_DURATION.labels(method=method, route=route).observe(elapsed)
            access_log.info(
                "request completed",
                extra={
                    "fields": {
                        "method": method,
                        "path": scope.get("path"),
                        "route": route,
                        "status": status_code,
                        "latency_ms": round(elapsed * 1000, 2),
                        "error_code": state.get("error_code"),
                        "user_id": state.get("user_id"),
                    }
                },
            )
            request_id_var.reset(rid_token)


def _route_template(scope: Scope) -> str:
    """Return the full route template (e.g. `/api/v1/documents/{id}`) so metric labels stay
    low-cardinality. Routes from included routers only know their path relative to the
    router prefix, so the prefix is recovered by matching the route's own regex against the
    request path. Unmatched requests (404s) share one label."""
    route = scope.get("route")
    if route is None:
        return "unmatched"
    relative = str(getattr(route, "path_format", None) or getattr(route, "path", route))
    regex = getattr(route, "path_regex", None)
    actual = str(scope.get("path", ""))
    if regex is None:
        return relative
    for index, char in enumerate(actual):
        if char == "/" and regex.fullmatch(actual[index:]):
            return actual[:index] + relative
    return relative
