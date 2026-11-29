from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings
from app.main import create_app

TEST_JWT_SECRET = "test-secret-key-that-is-at-least-32-chars-long"


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "jwt_secret": TEST_JWT_SECRET,
        "app_env": "test",
        "log_json": True,
        "log_level": "WARNING",
        "cors_origins": ["http://localhost:5173"],
    }
    values.update(overrides)
    # _env_file=None keeps a developer's local .env from leaking into tests.
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    # raise_app_exceptions=False: we want to assert on the 500 response that the
    # client actually receives, not on the exception re-raised by the test transport.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c
