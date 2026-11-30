"""Test doubles and helpers. The fake embedding provider is a deterministic bag-of-words
hash, so texts that share words score higher. The fake LLM returns scripted replies and
records every prompt, so tests can assert what was (and was not) sent to the model."""

import hashlib
import re
from collections.abc import AsyncIterator, Sequence

import httpx

from app.llm.base import LLMChunk, LLMUsage
from app.models.enums import UserRole
from app.rag.prompts import ChatMessage
from app.services.auth import AuthService
from tests.conftest import make_settings

DIM = 1536
ADMIN_PASSWORD = "admin-horse-battery-staple"
PASSWORD = "correct-horse-battery-staple"


class FakeEmbeddingProvider:
    dimensions = DIM

    @staticmethod
    def vector(text: str) -> list[float]:
        values = [0.0] * DIM
        for token in re.findall(r"[a-z0-9]+", text.lower()):
            index = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16) % DIM
            values[index] += 1.0
        norm = sum(v * v for v in values) ** 0.5
        return [v / norm for v in values] if norm else values

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.vector(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self.vector(text)


class FakeLLM:
    name = "fake"
    model = "fake-model"

    def __init__(self, reply: str, *, fail_with: Exception | None = None) -> None:
        self.reply = reply
        self.fail_with = fail_with
        self.calls: list[list[ChatMessage]] = []
        self.closed_streams = 0

    async def stream(
        self, messages: Sequence[ChatMessage], *, temperature: float = 0.0, max_output_tokens: int = 700
    ) -> AsyncIterator[LLMChunk]:
        self.calls.append(list(messages))
        try:
            if self.fail_with is not None:
                raise self.fail_with
            words = self.reply.split(" ")
            half = len(words) // 2
            yield LLMChunk(text=" ".join(words[:half]) + " ")
            yield LLMChunk(text=" ".join(words[half:]))
            yield LLMChunk(usage=LLMUsage(input_tokens=120, output_tokens=25))
        finally:
            self.closed_streams += 1


async def register_user(client: httpx.AsyncClient, email: str, name: str = "Customer") -> None:
    response = await client.post(
        "/api/v1/auth/register", json={"email": email, "full_name": name, "password": PASSWORD}
    )
    assert response.status_code == 201, response.text


async def login(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> dict[str, str]:
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def customer_headers(client: httpx.AsyncClient, email: str = "customer@example.com") -> dict[str, str]:
    await register_user(client, email)
    return await login(client, email)


async def admin_headers(app, client: httpx.AsyncClient, email: str = "admin@example.com") -> dict[str, str]:
    async with app.state.session_factory() as session:
        await AuthService(session, app.state.settings).create_staff_account(
            email=email, full_name="Admin", password=ADMIN_PASSWORD, role=UserRole.ADMIN
        )
    return await login(client, email, ADMIN_PASSWORD)


async def create_kb(client: httpx.AsyncClient, headers: dict[str, str], name: str = "ShopSphere") -> str:
    response = await client.post("/api/v1/knowledge-bases", json={"name": name}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def upload_text(
    client: httpx.AsyncClient, headers: dict[str, str], kb_id: str, filename: str, text: str
) -> dict:
    response = await client.post(
        f"/api/v1/knowledge-bases/{kb_id}/documents",
        files={"file": (filename, text.encode("utf-8"), "text/markdown")},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    return response.json()


def settings_for_tests(**overrides: object):
    return make_settings(**overrides)
