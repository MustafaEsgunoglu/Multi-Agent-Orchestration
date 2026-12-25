"""Tenant-scoped RAG knowledge collections, document ingestion, and hybrid search endpoints."""

from __future__ import annotations

import base64
import binascii
import logging
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_secret
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import ApiKey, DocumentChunk, KnowledgeCollection, KnowledgeDocument
from app.db.rls import get_tenant_db
from app.rag.catalog import resolve_embedding_config
from app.rag.chunker import chunk_text
from app.rag.parser import parse_document_bytes
from app.rag.retriever import LiteLLMEmbeddingClient, hybrid_retrieve_chunks

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/rag", tags=["rag"])

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024  # 10 MB


class KnowledgeCollectionCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    color: str = Field(default="sky", max_length=24)


class KnowledgeCollectionUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    color: str | None = Field(default=None, max_length=24)


class KnowledgeCollectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    workspace_id: UUID
    name: str
    description: str | None
    color: str
    document_count: int = 0
    created_at: datetime
    updated_at: datetime


class DocumentIngestRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(default="text/plain", max_length=120)
    content_base64: str | None = None
    content_text: str | None = None
    collection_id: UUID | None = None
    api_key_id: UUID | None = None
    embedding_model: str = Field(default="text-embedding-3-small", max_length=120)


class DocumentUpdateRequest(BaseModel):
    collection_id: UUID | None = None


class KnowledgeDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    workspace_id: UUID
    collection_id: UUID | None = None
    filename: str
    content_type: str
    status: str
    chunk_count: int
    created_at: datetime


class RagSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=5, ge=1, le=20)
    collection_ids: list[UUID] = Field(default_factory=list)
    api_key_id: UUID | None = None
    embedding_model: str = Field(default="text-embedding-3-small", max_length=120)


class RagSearchHit(BaseModel):
    document_id: UUID
    filename: str
    chunk_index: int
    content: str
    score: float
    collection_id: UUID | None = None


async def _get_collection_or_404(
    db: AsyncSession,
    ctx: TenantContext,
    collection_id: UUID,
) -> KnowledgeCollection:
    collection = await db.scalar(
        select(KnowledgeCollection).where(
            KnowledgeCollection.id == collection_id,
            KnowledgeCollection.tenant_id == ctx.tenant_id,
            KnowledgeCollection.workspace_id == ctx.workspace_id,
        )
    )
    if collection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Knowledge collection not found.",
        )
    return collection


async def _get_collection_document_count(
    db: AsyncSession,
    ctx: TenantContext,
    collection_id: UUID,
) -> int:
    count = await db.scalar(
        select(func.count(KnowledgeDocument.id)).where(
            KnowledgeDocument.tenant_id == ctx.tenant_id,
            KnowledgeDocument.workspace_id == ctx.workspace_id,
            KnowledgeDocument.collection_id == collection_id,
        )
    )
    return int(count or 0)


async def _resolve_request_embedding(
    db: AsyncSession,
    ctx: TenantContext,
    *,
    api_key_id: UUID | None,
    embedding_model: str,
) -> tuple[str | None, str | None, int | None]:
    if api_key_id is not None:
        key_rec = await db.scalar(
            select(ApiKey).where(
                ApiKey.id == api_key_id,
                ApiKey.tenant_id == ctx.tenant_id,
                ApiKey.workspace_id == ctx.workspace_id,
            )
        )
        if key_rec is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found.")
        api_key_plain = decrypt_secret(key_rec.encrypted_key, aad=str(ctx.tenant_id))
        return (embedding_model, api_key_plain, None)

    resolved = await resolve_embedding_config(db, ctx)
    if resolved is not None:
        return resolved
    return (None, None, None)


@router.get("/collections", response_model=list[KnowledgeCollectionResponse])
async def list_collections(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> list[KnowledgeCollectionResponse]:
    doc_count_expr = func.count(KnowledgeDocument.id).label("document_count")
    stmt = (
        select(KnowledgeCollection, doc_count_expr)
        .outerjoin(
            KnowledgeDocument,
            (KnowledgeDocument.collection_id == KnowledgeCollection.id)
            & (KnowledgeDocument.tenant_id == ctx.tenant_id)
            & (KnowledgeDocument.workspace_id == ctx.workspace_id),
        )
        .where(
            KnowledgeCollection.tenant_id == ctx.tenant_id,
            KnowledgeCollection.workspace_id == ctx.workspace_id,
        )
        .group_by(KnowledgeCollection.id)
        .order_by(KnowledgeCollection.name.asc())
    )
    rows = (await db.execute(stmt)).all()
    results: list[KnowledgeCollectionResponse] = []
    for row in rows:
        col = row[0]
        count = int(row[1] or 0)
        results.append(
            KnowledgeCollectionResponse(
                id=col.id,
                tenant_id=col.tenant_id,
                workspace_id=col.workspace_id,
                name=col.name,
                description=col.description,
                color=col.color,
                document_count=count,
                created_at=col.created_at,
                updated_at=col.updated_at,
            )
        )
    return results


@router.post(
    "/collections",
    response_model=KnowledgeCollectionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_collection(
    payload: KnowledgeCollectionCreateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> KnowledgeCollectionResponse:
    existing = await db.scalar(
        select(KnowledgeCollection).where(
            KnowledgeCollection.tenant_id == ctx.tenant_id,
            KnowledgeCollection.workspace_id == ctx.workspace_id,
            KnowledgeCollection.name == payload.name,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Collection '{payload.name}' already exists in this workspace.",
        )

    col = KnowledgeCollection(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name=payload.name,
        description=payload.description,
        color=payload.color,
    )
    db.add(col)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Collection '{payload.name}' already exists in this workspace.",
        ) from exc

    return KnowledgeCollectionResponse(
        id=col.id,
        tenant_id=col.tenant_id,
        workspace_id=col.workspace_id,
        name=col.name,
        description=col.description,
        color=col.color,
        document_count=0,
        created_at=col.created_at,
        updated_at=col.updated_at,
    )


@router.patch("/collections/{collection_id}", response_model=KnowledgeCollectionResponse)
async def update_collection(
    collection_id: UUID,
    payload: KnowledgeCollectionUpdateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> KnowledgeCollectionResponse:
    col = await _get_collection_or_404(db, ctx, collection_id)
    fields = payload.model_fields_set

    if "name" in fields and payload.name is not None:
        if payload.name != col.name:
            duplicate = await db.scalar(
                select(KnowledgeCollection).where(
                    KnowledgeCollection.tenant_id == ctx.tenant_id,
                    KnowledgeCollection.workspace_id == ctx.workspace_id,
                    KnowledgeCollection.name == payload.name,
                    KnowledgeCollection.id != collection_id,
                )
            )
            if duplicate is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Collection '{payload.name}' already exists in this workspace.",
                )
        col.name = payload.name

    if "description" in fields:
        col.description = payload.description

    if "color" in fields and payload.color is not None:
        col.color = payload.color

    try:
        await db.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A collection with this name already exists in this workspace.",
        ) from exc

    doc_count = await _get_collection_document_count(db, ctx, col.id)
    return KnowledgeCollectionResponse(
        id=col.id,
        tenant_id=col.tenant_id,
        workspace_id=col.workspace_id,
        name=col.name,
        description=col.description,
        color=col.color,
        document_count=doc_count,
        created_at=col.created_at,
        updated_at=col.updated_at,
    )


@router.delete("/collections/{collection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_collection(
    collection_id: UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> Response:
    col = await _get_collection_or_404(db, ctx, collection_id)
    await db.delete(col)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/documents",
    response_model=KnowledgeDocumentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_document(
    payload: DocumentIngestRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> KnowledgeDocumentResponse:
    if payload.collection_id is not None:
        await _get_collection_or_404(db, ctx, payload.collection_id)

    if payload.content_base64:
        try:
            raw_bytes = base64.b64decode(payload.content_base64.encode("ascii"), validate=True)
        except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid base64 payload.",
            ) from exc
    elif payload.content_text is not None:
        raw_bytes = payload.content_text.encode("utf-8")
    else:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Either content_base64 or content_text is required.",
        )

    if len(raw_bytes) > MAX_DOCUMENT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Document exceeds maximum allowed size of {MAX_DOCUMENT_BYTES} bytes.",
        )

    try:
        parsed = parse_document_bytes(
            raw_bytes, filename=payload.filename, content_type=payload.content_type
        )
    except Exception as exc:  # noqa: BLE001 — reject corrupt/invalid documents cleanly
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to parse document: {type(exc).__name__}",
        ) from None
    chunks = chunk_text(parsed.text)

    resolved_model, api_key_plain, emb_dimensions = await _resolve_request_embedding(
        db,
        ctx,
        api_key_id=payload.api_key_id,
        embedding_model=payload.embedding_model,
    )

    embeddings: list[list[float] | None] = [None] * len(chunks)
    if chunks and resolved_model and api_key_plain:
        try:
            vectors = await LiteLLMEmbeddingClient().aembed(
                [c.content for c in chunks],
                model=resolved_model,
                api_key=api_key_plain,
                dimensions=emb_dimensions,
            )
            embeddings = list(vectors)
        except Exception as exc:  # noqa: BLE001 - fall back to FTS-only indexing
            logger.warning(
                "Document embedding failed with model %s; falling back to FTS indexing: %s",
                resolved_model,
                type(exc).__name__,
            )
            embeddings = [None] * len(chunks)

    has_embeddings = any(v is not None for v in embeddings)
    if has_embeddings:
        doc_status = "indexed"
    elif chunks:
        doc_status = "indexed_fts"
    else:
        doc_status = "parsed"

    doc = KnowledgeDocument(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        collection_id=payload.collection_id,
        filename=payload.filename,
        content_type=payload.content_type,
        status=doc_status,
        chunk_count=len(chunks),
        metadata_json={"page_count": parsed.page_count, **parsed.metadata},
    )
    db.add(doc)
    await db.flush()

    for chunk, vec in zip(chunks, embeddings, strict=False):
        db.add(
            DocumentChunk(
                tenant_id=ctx.tenant_id,
                workspace_id=ctx.workspace_id,
                document_id=doc.id,
                chunk_index=chunk.index,
                content=chunk.content,
                embedding=vec,
                embedding_model=(resolved_model if vec is not None else None),
                search_vector=func.to_tsvector("simple", chunk.content),
                metadata_json={"char_start": chunk.char_start, "char_end": chunk.char_end},
            )
        )
    await db.flush()
    return KnowledgeDocumentResponse.model_validate(doc)


@router.get("/documents", response_model=list[KnowledgeDocumentResponse])
async def list_documents(
    collection_id: UUID | None = None,
    uncategorized: bool = False,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> list[KnowledgeDocumentResponse]:
    filters = [
        KnowledgeDocument.tenant_id == ctx.tenant_id,
        KnowledgeDocument.workspace_id == ctx.workspace_id,
    ]
    if uncategorized:
        filters.append(KnowledgeDocument.collection_id.is_(None))
    elif collection_id is not None:
        filters.append(KnowledgeDocument.collection_id == collection_id)

    rows = await db.scalars(
        select(KnowledgeDocument)
        .where(*filters)
        .order_by(KnowledgeDocument.created_at.desc())
    )
    return [KnowledgeDocumentResponse.model_validate(d) for d in rows.all()]


@router.patch("/documents/{document_id}", response_model=KnowledgeDocumentResponse)
async def update_document(
    document_id: UUID,
    payload: DocumentUpdateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> KnowledgeDocumentResponse:
    doc = await db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.tenant_id == ctx.tenant_id,
            KnowledgeDocument.workspace_id == ctx.workspace_id,
        )
    )
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )

    if "collection_id" in payload.model_fields_set:
        if payload.collection_id is not None:
            await _get_collection_or_404(db, ctx, payload.collection_id)
        doc.collection_id = payload.collection_id
    await db.flush()
    return KnowledgeDocumentResponse.model_validate(doc)


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> Response:
    doc = await db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.tenant_id == ctx.tenant_id,
            KnowledgeDocument.workspace_id == ctx.workspace_id,
        )
    )
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )
    await db.delete(doc)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/search", response_model=list[RagSearchHit])
async def search_knowledge_base(
    payload: RagSearchRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> list[RagSearchHit]:
    resolved_model, api_key_plain, emb_dimensions = await _resolve_request_embedding(
        db,
        ctx,
        api_key_id=payload.api_key_id,
        embedding_model=payload.embedding_model,
    )

    hits = await hybrid_retrieve_chunks(
        db,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        query=payload.query,
        top_k=payload.top_k,
        collection_ids=payload.collection_ids,
        api_key=api_key_plain,
        embedding_model=resolved_model,
        embedding_dimensions=emb_dimensions,
    )
    return [
        RagSearchHit(
            document_id=h.document_id,
            filename=h.filename,
            chunk_index=h.chunk_index,
            content=h.content,
            score=h.score,
            collection_id=h.collection_id,
        )
        for h in hits
    ]
