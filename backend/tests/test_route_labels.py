"""Metric and access-log labels use the full route template, including included-router prefixes."""

import httpx

from app.core.config import Settings
from app.main import create_app
from tests.conftest import TEST_JWT_SECRET


async def test_included_router_route_label_has_full_prefix() -> None:
    app = create_app(Settings(_env_file=None, jwt_secret=TEST_JWT_SECRET, app_env="test", log_level="WARNING"))
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Rejected by request validation before any database access.
        await client.post("/api/v1/auth/refresh", json={})
        text = (await client.get("/metrics")).text

    assert 'route="/api/v1/auth/refresh"' in text
    assert 'route="/auth/refresh"' not in text
