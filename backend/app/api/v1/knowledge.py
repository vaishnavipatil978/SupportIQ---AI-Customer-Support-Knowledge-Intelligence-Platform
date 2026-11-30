"""Knowledge bases and their documents. Administrators manage content; any signed-in user
can read the catalogue."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status

from app.api.deps import (
    AppSettings,
    CurrentUser,
    DbSession,
    Queue,
    Storage,
    require_roles,
)
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.knowledge import (
    DocumentOut,
    DocumentPage,
    DocumentStatusOut,
    KnowledgeBaseCreate,
    KnowledgeBaseOut,
    KnowledgeBasePage,
    KnowledgeBaseUpdate,
    URLIngestRequest,
)
from app.services.knowledge import KnowledgeBaseService

router = APIRouter(prefix="/knowledge-bases", tags=["knowledge bases"])

AdminUser = Annotated[User, Depends(require_roles(UserRole.ADMIN))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]


def _service(session: DbSession, storage: Storage, queue: Queue, settings: AppSettings) -> KnowledgeBaseService:
    return KnowledgeBaseService(session, storage, queue, settings)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=KnowledgeBaseOut,
             summary="Create a knowledge base (admin)")
async def create_knowledge_base(
    body: KnowledgeBaseCreate, admin: AdminUser, session: DbSession, storage: Storage, queue: Queue,
    settings: AppSettings,
) -> KnowledgeBaseOut:
    kb = await _service(session, storage, queue, settings).create(
        actor=admin, name=body.name, description=body.description
    )
    return KnowledgeBaseOut.model_validate(kb)


@router.get("", response_model=KnowledgeBasePage, summary="List knowledge bases")
async def list_knowledge_bases(
    _: CurrentUser, session: DbSession, storage: Storage, queue: Queue, settings: AppSettings,
    limit: Limit = 20, offset: Offset = 0,
) -> KnowledgeBasePage:
    items, total = await _service(session, storage, queue, settings).list_bases(limit=limit, offset=offset)
    return KnowledgeBasePage(items=[KnowledgeBaseOut.model_validate(i) for i in items], total=total,
                             limit=limit, offset=offset)


@router.get("/{kb_id}", response_model=KnowledgeBaseOut, summary="Get a knowledge base")
async def get_knowledge_base(
    kb_id: UUID, _: CurrentUser, session: DbSession, storage: Storage, queue: Queue, settings: AppSettings,
) -> KnowledgeBaseOut:
    kb = await _service(session, storage, queue, settings).get(kb_id)
    return KnowledgeBaseOut.model_validate(kb)


@router.patch("/{kb_id}", response_model=KnowledgeBaseOut, summary="Update a knowledge base (admin)")
async def update_knowledge_base(
    kb_id: UUID, body: KnowledgeBaseUpdate, admin: AdminUser, session: DbSession, storage: Storage,
    queue: Queue, settings: AppSettings,
) -> KnowledgeBaseOut:
    kb = await _service(session, storage, queue, settings).update(
        actor=admin,
        kb_id=kb_id,
        name=body.name,
        description=body.description,
        description_set="description" in body.model_fields_set,
    )
    return KnowledgeBaseOut.model_validate(kb)


@router.delete("/{kb_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a knowledge base (admin)")
async def delete_knowledge_base(
    kb_id: UUID, admin: AdminUser, session: DbSession, storage: Storage, queue: Queue, settings: AppSettings,
) -> Response:
    await _service(session, storage, queue, settings).delete(actor=admin, kb_id=kb_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- documents ----------------------------------------------------------------


@router.post(
    "/{kb_id}/documents",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentOut,
    summary="Upload a document (admin); processing happens in the background",
    responses={413: {"description": "File too large"}, 415: {"description": "Unsupported file"}},
)
async def upload_document(
    kb_id: UUID,
    admin: AdminUser,
    session: DbSession,
    storage: Storage,
    queue: Queue,
    settings: AppSettings,
    file: Annotated[UploadFile, File()],
) -> DocumentOut:
    # Read one byte past the limit: enough to detect an oversized upload without buffering it all.
    content = await file.read(settings.max_upload_bytes + 1)
    document = await _service(session, storage, queue, settings).upload_file(
        actor=admin, kb_id=kb_id, filename=file.filename or "document", content=content
    )
    return DocumentOut.model_validate(document)


@router.post(
    "/{kb_id}/documents/url",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentOut,
    summary="Ingest a public web page (admin)",
    responses={400: {"description": "URL refused by the SSRF guard"}},
)
async def ingest_url(
    kb_id: UUID, body: URLIngestRequest, admin: AdminUser, session: DbSession, storage: Storage, queue: Queue,
    settings: AppSettings,
) -> DocumentOut:
    document = await _service(session, storage, queue, settings).upload_url(
        actor=admin, kb_id=kb_id, url=str(body.url), name=body.name
    )
    return DocumentOut.model_validate(document)


@router.get("/{kb_id}/documents", response_model=DocumentPage, summary="List documents in a knowledge base")
async def list_documents(
    kb_id: UUID, _: CurrentUser, session: DbSession, storage: Storage, queue: Queue, settings: AppSettings,
    limit: Limit = 20, offset: Offset = 0,
) -> DocumentPage:
    items, total = await _service(session, storage, queue, settings).list_documents(
        kb_id, limit=limit, offset=offset
    )
    return DocumentPage(items=[DocumentOut.model_validate(i) for i in items], total=total, limit=limit,
                        offset=offset)


@router.get("/{kb_id}/documents/{document_id}", response_model=DocumentOut, summary="Get a document")
async def get_document(
    kb_id: UUID, document_id: UUID, _: CurrentUser, session: DbSession, storage: Storage, queue: Queue,
    settings: AppSettings,
) -> DocumentOut:
    document = await _service(session, storage, queue, settings).get_document(kb_id, document_id)
    return DocumentOut.model_validate(document)


@router.get("/{kb_id}/documents/{document_id}/status", response_model=DocumentStatusOut,
            summary="Ingestion progress for a document")
async def get_document_status(
    kb_id: UUID, document_id: UUID, _: CurrentUser, session: DbSession, storage: Storage, queue: Queue,
    settings: AppSettings,
) -> DocumentStatusOut:
    document = await _service(session, storage, queue, settings).get_document(kb_id, document_id)
    return DocumentStatusOut(
        id=document.id,
        status=document.status,
        progress=document.progress,
        chunk_count=document.chunk_count,
        error_code=document.error_code,
        error_message=document.error_message,
        updated_at=document.updated_at,
    )


@router.delete("/{kb_id}/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete a document (admin)")
async def delete_document(
    kb_id: UUID, document_id: UUID, admin: AdminUser, session: DbSession, storage: Storage, queue: Queue,
    settings: AppSettings,
) -> Response:
    await _service(session, storage, queue, settings).delete_document(
        actor=admin, kb_id=kb_id, document_id=document_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
