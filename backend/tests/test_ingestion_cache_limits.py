"""Ingestion fetch rules, storage safety, answer cache, rate limiting and the pgvector store."""

import httpx
import pytest
from fakeredis import FakeAsyncRedis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select

from app.core.exceptions import BadRequestError
from app.models.document import Document
from app.repositories.knowledge import PgVectorStore
from app.services.answer_cache import AnswerCache
from app.services.ingestion import (
    MAX_FETCH_BYTES,
    IngestionError,
    IngestionService,
    fetch_public_url,
)
from app.services.storage import FileStorage
from tests.conftest import RagParts
from tests.helpers import admin_headers, create_kb, upload_text

PUBLIC_PAGE = "https://93.184.216.34/policy"  # documentation IP literal: no DNS lookup needed


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# --- URL fetching ------------------------------------------------------------------------


async def test_fetch_returns_html_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<h1>Policy</h1>", headers={"content-type": "text/html; charset=utf-8"})

    async with _client(handler) as client:
        body = await fetch_public_url(client, PUBLIC_PAGE)

    assert body == b"<h1>Policy</h1>"


async def test_redirect_to_private_address_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})

    async with _client(handler) as client:
        with pytest.raises(BadRequestError) as info:
            await fetch_public_url(client, PUBLIC_PAGE)

    assert info.value.code == "UNSAFE_URL"


async def test_too_many_redirects_fail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": PUBLIC_PAGE + "?next"})

    async with _client(handler) as client:
        with pytest.raises(IngestionError) as info:
            await fetch_public_url(client, PUBLIC_PAGE)

    assert info.value.code == "FETCH_FAILED"


async def test_binary_content_type_is_not_ingested() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"%PDF-1.4", headers={"content-type": "application/pdf"})

    async with _client(handler) as client:
        with pytest.raises(IngestionError) as info:
            await fetch_public_url(client, PUBLIC_PAGE)

    assert info.value.code == "FETCH_FAILED"


async def test_oversized_page_is_cut_off() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"a" * (MAX_FETCH_BYTES + 1),
                              headers={"content-type": "text/html"})

    async with _client(handler) as client:
        with pytest.raises(IngestionError) as info:
            await fetch_public_url(client, PUBLIC_PAGE)

    assert info.value.code == "FETCH_TOO_LARGE"


async def test_error_status_is_reported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    async with _client(handler) as client:
        with pytest.raises(IngestionError) as info:
            await fetch_public_url(client, PUBLIC_PAGE)

    assert "404" in info.value.message


# --- storage ---------------------------------------------------------------------------------


async def test_storage_refuses_traversal_and_unknown_names(tmp_path) -> None:
    storage = FileStorage(tmp_path)

    with pytest.raises(ValueError):
        await storage.read("../secret.txt")
    with pytest.raises(ValueError):
        await storage.save("evil.exe", b"x")


async def test_storage_round_trip(tmp_path) -> None:
    storage = FileStorage(tmp_path)
    name = "0123456789abcdef0123456789abcdef.txt"

    await storage.save(name, b"hello")
    assert await storage.read(name) == b"hello"
    await storage.delete(name)
    assert not (tmp_path / name).exists()


# --- answer cache -----------------------------------------------------------------------------


def test_cache_key_changes_with_knowledge_version_and_normalises_question() -> None:
    cache = AnswerCache(FakeAsyncRedis(), ttl_seconds=60, model="m")
    kb = "11111111-1111-1111-1111-111111111111"

    assert cache.key(kb, 1, "What is  the refund policy?") == cache.key(kb, 1, "what is the refund policy?")
    assert cache.key(kb, 1, "refund policy") != cache.key(kb, 2, "refund policy")


async def test_cache_round_trip_and_corrupt_entry_is_ignored() -> None:
    redis = FakeAsyncRedis()
    cache = AnswerCache(redis, ttl_seconds=60, model="m")
    key = cache.key("11111111-1111-1111-1111-111111111111", 1, "q")

    await cache.put(key, {"answer": "hi"})
    assert await cache.get(key) == {"answer": "hi"}

    await redis.set(key, "{not json")
    assert await cache.get(key) is None


async def test_cache_entries_expire() -> None:
    redis = FakeAsyncRedis()
    cache = AnswerCache(redis, ttl_seconds=120, model="m")
    key = cache.key("11111111-1111-1111-1111-111111111111", 1, "q")

    await cache.put(key, {"answer": "hi"})

    assert 0 < await redis.ttl(key) <= 120


class _BrokenRedis:
    async def get(self, key: str):
        raise RedisConnectionError("redis is down")

    async def set(self, key: str, value: str, ex: int | None = None):
        raise RedisConnectionError("redis is down")


async def test_cache_outage_degrades_to_no_cache() -> None:
    cache = AnswerCache(_BrokenRedis(), ttl_seconds=60, model="m")
    key = cache.key("11111111-1111-1111-1111-111111111111", 1, "q")

    assert await cache.get(key) is None
    await cache.put(key, {"answer": "hi"})  # must not raise


# --- rate limiting on authentication endpoints ----------------------------------------------


async def test_registration_is_rate_limited_per_ip(db_client, db_app) -> None:
    db_app.state.settings.rate_limit_anonymous = 2
    statuses = []
    for i in range(3):
        response = await db_client.post(
            "/api/v1/auth/register",
            json={"email": f"burst{i}@example.com", "full_name": "B", "password": "long-enough-password"},
        )
        statuses.append(response.status_code)

    assert statuses == [201, 201, 429]


async def test_rate_limit_store_outage_fails_closed(db_client, db_app) -> None:
    class DownRedis:
        async def incr(self, key: str):
            raise RedisConnectionError("down")

    db_app.state.redis = DownRedis()

    response = await db_client.post(
        "/api/v1/auth/login", json={"email": "x@example.com", "password": "whatever-password"}
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


# --- ingestion service with the real pgvector store ------------------------------------------


@pytest.mark.usefixtures("requires_vector")
async def test_pgvector_store_round_trip(rag_app: RagParts, db_client: httpx.AsyncClient, db_session) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)
    accepted = await upload_text(
        db_client, admin, kb_id, "refund.md",
        "# Refunds\n\nRefunds are processed within 5 to 7 business days for all orders.",
    )
    document = (await db_session.execute(select(Document).where(Document.id == accepted["id"]))).scalar_one()
    embeddings = rag_app.app.state.rag.embeddings

    await IngestionService(
        db_session,
        rag_app.app.state.storage,
        embeddings,
        rag_app.app.state.http,
        chunk_max_chars=900,
        chunk_overlap_chars=120,
        store=PgVectorStore(db_session),  # the production store
    ).run(document.id)

    query = await embeddings.embed_query("refunds processed within 5 to 7 business days for all orders")
    hits = await PgVectorStore(db_session).search(document.knowledge_base_id, query, limit=3)

    assert hits and hits[0].document_name == "refund.md"
    assert hits[0].score > 0.9
    assert await PgVectorStore(db_session).count_for_document(document.id) == len(hits)
