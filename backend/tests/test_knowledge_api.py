"""Knowledge bases and documents: management, access rules, upload and ingestion."""

from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from tests.conftest import RagParts
from tests.helpers import admin_headers, create_kb, customer_headers, upload_text

pytestmark = pytest.mark.db

REFUND_DOC = (
    "# Refund Policy\n\n"
    "Refunds are processed within 5 to 7 business days for all orders.\n\n"
    "## International orders\n\n"
    "International refunds can take up to 14 business days because of customs."
)


async def test_admin_creates_and_customers_read_knowledge_bases(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    customer = await customer_headers(db_client)

    kb_id = await create_kb(db_client, admin, "ShopSphere")
    listing = await db_client.get("/api/v1/knowledge-bases", headers=customer)
    single = await db_client.get(f"/api/v1/knowledge-bases/{kb_id}", headers=customer)

    assert listing.status_code == 200 and listing.json()["total"] == 1
    assert single.json()["name"] == "ShopSphere"
    assert single.json()["version"] == 1


async def test_customer_cannot_create_knowledge_base(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    customer = await customer_headers(db_client)

    response = await db_client.post("/api/v1/knowledge-bases", json={"name": "Nope"}, headers=customer)

    assert response.status_code == 403


async def test_duplicate_knowledge_base_name_is_conflict(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    await create_kb(db_client, admin, "Policies")

    response = await db_client.post("/api/v1/knowledge-bases", json={"name": " Policies "}, headers=admin)

    assert response.status_code == 409


async def test_upload_is_accepted_then_becomes_ready_with_chunks(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)

    accepted = await upload_text(db_client, admin, kb_id, "refund-policy.md", REFUND_DOC)
    status = await db_client.get(f"/api/v1/knowledge-bases/{kb_id}/documents/{accepted['id']}/status",
                                 headers=admin)

    assert accepted["status"] == "PENDING"
    body = status.json()
    assert body["status"] == "READY"
    assert body["progress"] == 100
    assert body["chunk_count"] >= 1
    assert body["error_code"] is None


async def test_ready_ingestion_bumps_knowledge_base_version(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)

    await upload_text(db_client, admin, kb_id, "refund-policy.md", REFUND_DOC)
    kb = await db_client.get(f"/api/v1/knowledge-bases/{kb_id}", headers=admin)

    assert kb.json()["version"] == 2


async def test_chunks_are_registered_with_the_vector_store(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)
    doc = await upload_text(db_client, admin, kb_id, "refund-policy.md", REFUND_DOC)

    stored = [c for c in rag_app.store._chunks if str(c.document_id) == doc["id"]]

    assert len(stored) >= 1
    assert all(c.knowledge_base_id is not None and len(c.embedding) == 1536 for c in stored)
    assert any(c.section_title == "International orders" for c in stored)


async def test_document_without_readable_text_is_failed_with_code(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)

    doc = await upload_text(db_client, admin, kb_id, "blank.txt", "   \n\n   ")
    status = await db_client.get(f"/api/v1/knowledge-bases/{kb_id}/documents/{doc['id']}/status", headers=admin)

    assert status.json()["status"] == "FAILED"
    assert status.json()["error_code"] == "NO_TEXT"


async def test_unsupported_file_type_is_rejected(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)

    response = await db_client.post(
        f"/api/v1/knowledge-bases/{kb_id}/documents",
        files={"file": ("malware.exe", b"MZ\x90\x00", "application/octet-stream")},
        headers=admin,
    )

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "UNSUPPORTED_MEDIA_TYPE"


async def test_oversized_upload_is_rejected(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)
    limit = rag_app.app.state.settings.max_upload_bytes

    response = await db_client.post(
        f"/api/v1/knowledge-bases/{kb_id}/documents",
        files={"file": ("big.txt", b"a" * (limit + 10), "text/plain")},
        headers=admin,
    )

    assert response.status_code == 413


async def test_customer_cannot_upload_documents(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    customer = await customer_headers(db_client)
    kb_id = await create_kb(db_client, admin)

    response = await db_client.post(
        f"/api/v1/knowledge-bases/{kb_id}/documents",
        files={"file": ("a.txt", b"hello world", "text/plain")},
        headers=customer,
    )

    assert response.status_code == 403


async def test_url_pointing_at_metadata_service_is_refused(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)

    response = await db_client.post(
        f"/api/v1/knowledge-bases/{kb_id}/documents/url",
        json={"url": "http://169.254.169.254/latest/meta-data/"},
        headers=admin,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "UNSAFE_URL"


async def test_documents_are_listed_and_scoped_to_their_knowledge_base(rag_app: RagParts, db_client: httpx.AsyncClient) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_a = await create_kb(db_client, admin, "A")
    kb_b = await create_kb(db_client, admin, "B")
    doc = await upload_text(db_client, admin, kb_a, "a.md", REFUND_DOC)

    wrong_kb = await db_client.get(f"/api/v1/knowledge-bases/{kb_b}/documents/{doc['id']}", headers=admin)
    listing = await db_client.get(f"/api/v1/knowledge-bases/{kb_a}/documents", headers=admin)

    assert wrong_kb.status_code == 404
    assert listing.json()["total"] == 1


async def test_deleting_document_removes_file_and_bumps_version(
    rag_app: RagParts, db_client: httpx.AsyncClient, db_session, tmp_path: Path
) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)
    doc = await upload_text(db_client, admin, kb_id, "refund-policy.md", REFUND_DOC)
    stored = (await db_session.execute(select(Document).where(Document.id == doc["id"]))).scalar_one()
    file_path = rag_app.app.state.storage.root / stored.storage_name
    assert file_path.exists()

    response = await db_client.delete(f"/api/v1/knowledge-bases/{kb_id}/documents/{doc['id']}", headers=admin)

    assert response.status_code == 204
    assert not file_path.exists()
    kb = (await db_session.execute(select(KnowledgeBase))).scalar_one()
    assert kb.version == 3  # 1 create + 1 ready + 1 delete


async def test_deleting_knowledge_base_cascades_documents(rag_app: RagParts, db_client: httpx.AsyncClient, db_session) -> None:
    admin = await admin_headers(rag_app.app, db_client)
    kb_id = await create_kb(db_client, admin)
    await upload_text(db_client, admin, kb_id, "refund-policy.md", REFUND_DOC)

    response = await db_client.delete(f"/api/v1/knowledge-bases/{kb_id}", headers=admin)

    assert response.status_code == 204
    remaining = (await db_session.execute(select(Document))).scalars().all()
    assert remaining == []
