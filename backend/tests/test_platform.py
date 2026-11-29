"""Phase 1 platform behaviour: health, request ids, error envelope, CORS, metrics, logging."""

import json
import logging

import httpx
import pytest
from fastapi import FastAPI

from app.core.logging import JsonFormatter, request_id_var

# --- health & metrics -------------------------------------------------------


async def test_health_returns_ok_and_request_id(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["version"] == "0.1.0"
    assert len(response.headers["X-Request-ID"]) == 32  # generated uuid4 hex


async def test_metrics_endpoint_exposes_prometheus_text(client: httpx.AsyncClient) -> None:
    await client.get("/health")
    response = await client.get("/metrics")

    assert response.status_code == 200
    assert "supportiq_http_requests_total" in response.text


async def test_metrics_use_route_template_not_raw_path(app: FastAPI, client: httpx.AsyncClient) -> None:
    @app.get("/items/{item_id}")
    async def get_item(item_id: int) -> dict[str, int]:
        return {"id": item_id}

    await client.get("/items/123")
    text = (await client.get("/metrics")).text

    assert 'route="/items/{item_id}"' in text
    assert 'route="/items/123"' not in text


# --- request correlation ----------------------------------------------------


async def test_valid_incoming_request_id_is_echoed(client: httpx.AsyncClient) -> None:
    response = await client.get("/health", headers={"X-Request-ID": "trace-abc12345"})

    assert response.headers["X-Request-ID"] == "trace-abc12345"


@pytest.mark.parametrize(
    "malicious_id",
    [
        "short",
        "x" * 65,
        "bad id with spaces",
        "newline\\ninjected-log-line",
        "\\u001b[31mansi-escape",
    ],
)
async def test_untrusted_request_id_is_replaced(client: httpx.AsyncClient, malicious_id: str) -> None:
    response = await client.get("/health", headers={"X-Request-ID": malicious_id})

    assert response.headers["X-Request-ID"] != malicious_id
    assert len(response.headers["X-Request-ID"]) == 32


# --- error envelope ----------------------------------------------------------


async def test_unknown_route_returns_error_envelope(client: httpx.AsyncClient) -> None:
    response = await client.get("/does-not-exist")

    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


async def test_validation_error_is_enveloped_and_does_not_echo_input(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    from pydantic import BaseModel

    class Payload(BaseModel):
        email: str
        age: int

    @app.post("/payload")
    async def accept(payload: Payload) -> dict[str, bool]:
        return {"ok": True}

    secret_looking = "SUPER-SECRET-VALUE-123"
    response = await client.post("/payload", json={"email": secret_looking, "age": "not-a-number"})

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert {d["field"] for d in body["error"]["details"]} == {"age"}
    assert secret_looking not in response.text


async def test_unhandled_exception_returns_generic_500_without_stack_trace(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("database password is hunter2")

    response = await client.get("/boom")

    assert response.status_code == 500
    body = response.json()
    assert body["error"] == {
        "code": "INTERNAL_ERROR",
        "message": "An unexpected error occurred",
        "request_id": response.headers["X-Request-ID"],
    }
    assert "hunter2" not in response.text
    assert "Traceback" not in response.text


# --- CORS --------------------------------------------------------------------


async def test_cors_allows_configured_origin(client: httpx.AsyncClient) -> None:
    response = await client.options(
        "/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


async def test_cors_rejects_unknown_origin(client: httpx.AsyncClient) -> None:
    response = await client.options(
        "/health",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert "access-control-allow-origin" not in response.headers


# --- structured logging -------------------------------------------------------


def test_json_formatter_emits_correlated_fields() -> None:
    formatter = JsonFormatter()
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    record.fields = {"latency_ms": 12.5}  # type: ignore[attr-defined]

    token = request_id_var.set("req-123")
    try:
        line = formatter.format(record)
    finally:
        request_id_var.reset(token)

    payload = json.loads(line)
    assert payload["message"] == "hello world"
    assert payload["request_id"] == "req-123"
    assert payload["level"] == "INFO"
    assert payload["fields"] == {"latency_ms": 12.5}


def test_json_formatter_includes_exception_text() -> None:
    formatter = JsonFormatter()
    try:
        raise ValueError("bad value")
    except ValueError:
        import sys

        record = logging.LogRecord("app.test", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())

    payload = json.loads(formatter.format(record))
    assert "ValueError: bad value" in payload["exc_info"]
