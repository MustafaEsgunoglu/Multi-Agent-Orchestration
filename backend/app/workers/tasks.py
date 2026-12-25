"""Background Celery tasks for async RAG document ingestion and long-running workflows."""

from __future__ import annotations

import asyncio
import base64
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.v1.executions import _sanitize_error_message
from app.core.config import get_settings
from app.core.crypto import decrypt_secret
from app.core.oauth import resolve_valid_oauth_access_token
from app.core.tenant import TenantContext
from app.db.base import build_async_connect_args, normalize_async_database_url
from app.db.models import ApiKey, DocumentChunk, ExecutionRun, KnowledgeDocument, RunStep, Workflow
from app.db.rls import set_tenant_context
from app.engine.checkpointer import get_checkpointer
from app.engine.compiler import compile_workflow
from app.engine.nodes import ExecutionRuntime
from app.engine.pool_resolver import resolve_workflow_pool_nodes
from app.engine.tool_runtime import build_agent_tool_provider, build_tool_executor
from app.rag.catalog import resolve_embedding_config
from app.rag.chunker import chunk_text
from app.rag.parser import parse_document_bytes
from app.rag.retriever import LiteLLMEmbeddingClient, RetrievedChunk, hybrid_retrieve_chunks
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _create_worker_session_factory() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """Create a fresh NullPool async engine + session factory for a single Celery task loop."""
    settings = get_settings()
    db_url = normalize_async_database_url(settings.database_url)
    engine = create_async_engine(
        db_url,
        poolclass=NullPool,
        future=True,
        connect_args=build_async_connect_args(db_url),
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, session_factory


async def _ingest_document_async(
    *,
    document_id: UUID,
    tenant_id: UUID,
    workspace_id: UUID,
    raw_bytes: bytes,
    filename: str,
    content_type: str,
    api_key_id: UUID | None = None,
    embedding_model: str = "text-embedding-3-small",
) -> dict[str, Any]:
    engine, session_factory = _create_worker_session_factory()
    worker_ctx = TenantContext(
        user_id=UUID(int=0),
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        role="owner",
    )
    try:
        try:
            parsed = parse_document_bytes(raw_bytes, filename=filename, content_type=content_type)
            chunks = chunk_text(parsed.text)

            async with session_factory() as db, db.begin():
                await set_tenant_context(db, tenant_id)

                resolved_model: str | None = embedding_model
                api_key_plain: str | None = None
                emb_dimensions: int | None = None
                if api_key_id is not None:
                    key_record = await db.scalar(
                        select(ApiKey).where(
                            ApiKey.id == api_key_id,
                            ApiKey.tenant_id == tenant_id,
                            ApiKey.workspace_id == workspace_id,
                        )
                    )
                    if key_record is not None:
                        api_key_plain = decrypt_secret(
                            key_record.encrypted_key, aad=str(tenant_id)
                        )
                        if (
                            "gemini" in embedding_model.lower()
                            or key_record.provider == "google"
                        ):
                            emb_dimensions = 1536
                else:
                    emb_cfg = await resolve_embedding_config(db, worker_ctx)
                    if emb_cfg is not None:
                        resolved_model, api_key_plain, emb_dimensions = emb_cfg
                    else:
                        resolved_model = None

                embeddings: list[list[float] | None] = [None] * len(chunks)
                if chunks and resolved_model and api_key_plain:
                    embedder = LiteLLMEmbeddingClient()
                    try:
                        vectors = await embedder.aembed(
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

                for chunk, vec in zip(chunks, embeddings, strict=False):
                    db.add(
                        DocumentChunk(
                            tenant_id=tenant_id,
                            workspace_id=workspace_id,
                            document_id=document_id,
                            chunk_index=chunk.index,
                            content=chunk.content,
                            embedding=vec,
                            embedding_model=(resolved_model if vec is not None else None),
                            search_vector=func.to_tsvector("simple", chunk.content),
                            metadata_json={
                                "char_start": chunk.char_start,
                                "char_end": chunk.char_end,
                            },
                        )
                    )

                doc = await db.scalar(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.id == document_id,
                        KnowledgeDocument.tenant_id == tenant_id,
                        KnowledgeDocument.workspace_id == workspace_id,
                    )
                )
                if doc is not None:
                    doc.status = doc_status
                    doc.chunk_count = len(chunks)
                    doc.metadata_json = {**doc.metadata_json, "page_count": parsed.page_count}

            return {"document_id": str(document_id), "chunk_count": len(chunks), "status": doc_status}
        except Exception:
            async with session_factory() as err_db, err_db.begin():
                await set_tenant_context(err_db, tenant_id)
                doc = await err_db.scalar(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.id == document_id,
                        KnowledgeDocument.tenant_id == tenant_id,
                        KnowledgeDocument.workspace_id == workspace_id,
                    )
                )
                if doc is not None:
                    doc.status = "failed"
            raise
    finally:
        await engine.dispose()


@celery_app.task(name="orchestrator.ingest_document")
def ingest_document_task(
    document_id: str,
    tenant_id: str,
    workspace_id: str,
    raw_bytes_b64: str,
    filename: str,
    content_type: str = "application/pdf",
    api_key_id: str | None = None,
    embedding_model: str = "text-embedding-3-small",
) -> dict[str, Any]:
    """Celery task: parse PDF/text with PyMuPDF, chunk, embed via LiteLLM, persist to pgvector."""
    return asyncio.run(
        _ingest_document_async(
            document_id=UUID(document_id),
            tenant_id=UUID(tenant_id),
            workspace_id=UUID(workspace_id),
            raw_bytes=base64.b64decode(raw_bytes_b64.encode("ascii")),
            filename=filename,
            content_type=content_type,
            api_key_id=UUID(api_key_id) if api_key_id else None,
            embedding_model=embedding_model,
        )
    )


async def _execute_workflow_bg(
    *,
    run_id: UUID,
    workflow_id: UUID,
    tenant_id: UUID,
    workspace_id: UUID,
    input_payload: dict[str, Any],
) -> dict[str, Any]:
    engine, session_factory = _create_worker_session_factory()
    worker_ctx = TenantContext(
        user_id=UUID(int=0),
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        role="owner",
    )
    try:
        try:
            async with session_factory() as db, db.begin():
                await set_tenant_context(db, tenant_id)
                workflow = await db.scalar(
                    select(Workflow).where(
                        Workflow.id == workflow_id,
                        Workflow.tenant_id == tenant_id,
                        Workflow.workspace_id == workspace_id,
                    )
                )
                run = await db.scalar(
                    select(ExecutionRun).where(
                        ExecutionRun.id == run_id,
                        ExecutionRun.tenant_id == tenant_id,
                        ExecutionRun.workspace_id == workspace_id,
                    )
                )
                if workflow is None or run is None:
                    return {"status": "not_found"}

                async def resolve_key(key_id: UUID | None) -> str | None:
                    if key_id is None:
                        return None
                    rec = await db.scalar(
                        select(ApiKey).where(
                            ApiKey.id == key_id,
                            ApiKey.tenant_id == tenant_id,
                            ApiKey.workspace_id == workspace_id,
                        )
                    )
                    if rec is None:
                        raise ValueError(f"Referenced API key '{key_id}' not found in workspace.")
                    return decrypt_secret(rec.encrypted_key, aad=str(tenant_id))

                async def rag_retriever(
                    query: str,
                    top_k: int,
                    collection_ids: list[UUID],
                ) -> list[RetrievedChunk]:
                    emb_cfg = await resolve_embedding_config(db, worker_ctx)
                    embedding_model, api_key, embedding_dimensions = (
                        emb_cfg if emb_cfg is not None else (None, None, None)
                    )
                    return await hybrid_retrieve_chunks(
                        db,
                        tenant_id=tenant_id,
                        workspace_id=workspace_id,
                        query=query,
                        top_k=top_k,
                        collection_ids=collection_ids or None,
                        api_key=api_key,
                        embedding_model=embedding_model,
                        embedding_dimensions=embedding_dimensions,
                    )

                async def resolve_oauth_token(connection_id: UUID) -> str:
                    return await resolve_valid_oauth_access_token(
                        db,
                        tenant_id,
                        workspace_id,
                        connection_id,
                    )

                resolved_def = await resolve_workflow_pool_nodes(
                    db, worker_ctx, workflow.definition
                )
                runtime = ExecutionRuntime(
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    api_key_resolver=resolve_key,
                    rag_retriever=rag_retriever,
                    tool_executor=build_tool_executor(
                        db,
                        tenant_id,
                        workspace_id,
                        rag_retriever=rag_retriever,
                        api_key_resolver=resolve_key,
                        oauth_token_resolver=resolve_oauth_token,
                    ),
                    agent_tool_provider=build_agent_tool_provider(
                        db,
                        tenant_id,
                        workspace_id,
                        api_key_resolver=resolve_key,
                        oauth_token_resolver=resolve_oauth_token,
                    ),
                )
                compiled = compile_workflow(
                    resolved_def,
                    runtime,
                    checkpointer=get_checkpointer(),
                )
                result = await compiled.ainvoke(input_payload, thread_id=str(run.id))

                run.status = result.status
                run.output_payload = result.output
                run.total_tokens = result.total_tokens
                run.estimated_cost_usd = Decimal(str(result.total_cost_usd))
                if result.status == "completed":
                    run.completed_at = datetime.now(UTC)

                for metric in result.step_metrics:
                    db.add(
                        RunStep(
                            tenant_id=tenant_id,
                            workspace_id=workspace_id,
                            run_id=run.id,
                            node_id=str(metric.get("node_id", "unknown")),
                            node_type=str(metric.get("node_type", "unknown")),
                            status=str(metric.get("status", "completed")),
                            prompt_tokens=int(metric.get("prompt_tokens", 0)),
                            completion_tokens=int(metric.get("completion_tokens", 0)),
                            estimated_cost_usd=Decimal(str(metric.get("estimated_cost_usd", 0.0))),
                            latency_ms=metric.get("latency_ms"),
                        )
                    )

            return {"run_id": str(run_id), "status": result.status}
        except Exception as exc:
            async with session_factory() as err_db, err_db.begin():
                await set_tenant_context(err_db, tenant_id)
                run = await err_db.scalar(
                    select(ExecutionRun).where(
                        ExecutionRun.id == run_id,
                        ExecutionRun.tenant_id == tenant_id,
                        ExecutionRun.workspace_id == workspace_id,
                    )
                )
                if run is not None:
                    run.status = "failed"
                    run.error_message = _sanitize_error_message(exc)
                    run.completed_at = datetime.now(UTC)
            raise
    finally:
        await engine.dispose()


@celery_app.task(name="orchestrator.execute_workflow_async")
def execute_workflow_async_task(
    run_id: str,
    workflow_id: str,
    tenant_id: str,
    workspace_id: str,
    input_payload: dict[str, Any],
) -> dict[str, Any]:
    """Celery task: execute a long-running multi-agent workflow under strict tenant RLS."""
    return asyncio.run(
        _execute_workflow_bg(
            run_id=UUID(run_id),
            workflow_id=UUID(workflow_id),
            tenant_id=UUID(tenant_id),
            workspace_id=UUID(workspace_id),
            input_payload=input_payload,
        )
    )
