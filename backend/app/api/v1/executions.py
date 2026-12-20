"""Workflow execution, live SSE streaming, HITL resume, and run history endpoints."""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import decrypt_secret
from app.core.oauth import resolve_valid_oauth_access_token
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import ApiKey, ExecutionRun, RunStep, Workflow
from app.db.rls import get_tenant_db
from app.engine.compiler import compile_workflow
from app.engine.nodes import ExecutionRuntime, RagRetriever
from app.engine.pool_resolver import resolve_workflow_pool_nodes
from app.engine.tool_runtime import (
    OAuthTokenResolver,
    build_agent_tool_provider,
    build_tool_executor,
)
from app.rag.catalog import resolve_embedding_config
from app.rag.parser import parse_document_bytes
from app.rag.retriever import RetrievedChunk, hybrid_retrieve_chunks
from app.schemas.execution import (
    ExecuteWorkflowRequest,
    ExecutionRunResponse,
    ParseAttachmentRequest,
    ResumeRunRequest,
    RunAttachmentResponse,
    RunStepResponse,
)
from app.schemas.workflow import WorkflowDefinition

router = APIRouter(tags=["executions"])

# Process-local checkpointer fallback for local dev/HITL testing.
# Production deployments inject AsyncPostgresSaver backed by PostgreSQL.
_DEFAULT_CHECKPOINTER = MemorySaver()


def _make_api_key_resolver(db: AsyncSession, ctx: TenantContext):
    async def resolve(api_key_id: UUID | None) -> str | None:
        if api_key_id is None:
            return None
        record = await db.scalar(
            select(ApiKey).where(
                ApiKey.id == api_key_id,
                ApiKey.tenant_id == ctx.tenant_id,
                ApiKey.workspace_id == ctx.workspace_id,
            )
        )
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Referenced API key '{api_key_id}' not found in workspace.",
            )
        return decrypt_secret(record.encrypted_key, aad=str(ctx.tenant_id))

    return resolve


def _make_rag_retriever(db: AsyncSession, ctx: TenantContext) -> RagRetriever:
    async def retrieve(
        query: str,
        top_k: int,
        collection_ids: list[UUID],
    ) -> list[RetrievedChunk]:
        emb_cfg = await resolve_embedding_config(db, ctx)
        embedding_model, api_key, embedding_dimensions = (
            emb_cfg if emb_cfg is not None else (None, None, None)
        )
        return await hybrid_retrieve_chunks(
            db,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            query=query,
            top_k=top_k,
            collection_ids=collection_ids or None,
            api_key=api_key,
            embedding_model=embedding_model,
            embedding_dimensions=embedding_dimensions,
        )

    return retrieve


async def _load_workflow(
    db: AsyncSession,
    ctx: TenantContext,
    workflow_id: UUID,
) -> Workflow:
    workflow = await db.scalar(
        select(Workflow).where(
            Workflow.id == workflow_id,
            Workflow.tenant_id == ctx.tenant_id,
            Workflow.workspace_id == ctx.workspace_id,
        )
    )
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")
    return workflow


def _make_oauth_token_resolver(db: AsyncSession, ctx: TenantContext) -> OAuthTokenResolver:
    async def resolve(connection_id: UUID) -> str:
        return await resolve_valid_oauth_access_token(
            db,
            ctx.tenant_id,
            ctx.workspace_id,
            connection_id,
        )

    return resolve


def _build_runtime(db: AsyncSession, ctx: TenantContext) -> ExecutionRuntime:
    api_key_resolver = _make_api_key_resolver(db, ctx)
    oauth_token_resolver = _make_oauth_token_resolver(db, ctx)
    rag_retriever = _make_rag_retriever(db, ctx)
    return ExecutionRuntime(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        api_key_resolver=api_key_resolver,
        rag_retriever=rag_retriever,
        tool_executor=build_tool_executor(
            db,
            ctx.tenant_id,
            ctx.workspace_id,
            api_key_resolver=api_key_resolver,
            oauth_token_resolver=oauth_token_resolver,
            rag_retriever=rag_retriever,
        ),
        agent_tool_provider=build_agent_tool_provider(
            db,
            ctx.tenant_id,
            ctx.workspace_id,
            api_key_resolver=api_key_resolver,
            oauth_token_resolver=oauth_token_resolver,
        ),
    )


def _format_sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


_IMAGE_EXTENSIONS: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_IMAGE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp"}
_DOC_EXTENSIONS: dict[str, str] = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
}
_MAX_IMAGE_BYTES = 5 * 1024 * 1024
_MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
_MAX_EXTRACTED_CHARS = 60_000


@router.post(
    "/executions/attachments/parse",
    response_model=RunAttachmentResponse,
)
async def parse_execution_attachment(
    payload: ParseAttachmentRequest,
) -> RunAttachmentResponse:
    """Statelessly validate and parse an uploaded image or document attachment."""
    raw_b64 = payload.content_base64.strip()
    if raw_b64.startswith("data:") and ";base64," in raw_b64:
        raw_b64 = raw_b64.split(";base64,", 1)[1]
    clean_b64 = re.sub(r"\s+", "", raw_b64)
    if not clean_b64:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Attachment base64 payload is empty.",
        )

    max_b64_len = (_MAX_DOCUMENT_BYTES * 4) // 3 + 16
    if len(clean_b64) > max_b64_len:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Attachment payload exceeds the 10 MB limit.",
        )

    try:
        raw_bytes = base64.b64decode(clean_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base64 encoding for attachment.",
        ) from exc

    ext = Path(payload.filename).suffix.lower()
    raw_mime = (payload.content_type or "").split(";", 1)[0].strip().lower()

    is_image = ext in _IMAGE_EXTENSIONS or raw_mime in _IMAGE_MIME_TYPES
    if is_image:
        if len(raw_bytes) > _MAX_IMAGE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Image attachment exceeds the 5 MB limit.",
            )
        mime = _IMAGE_EXTENSIONS.get(ext) or raw_mime
        return RunAttachmentResponse(
            id=str(uuid4()),
            kind="image",
            filename=payload.filename,
            content_type=mime,
            size_bytes=len(raw_bytes),
            data_url=f"data:{mime};base64,{clean_b64}",
            extracted_text=None,
            page_count=None,
            truncated=False,
        )

    is_document = (
        ext in _DOC_EXTENSIONS
        or raw_mime == "application/pdf"
        or raw_mime.startswith("text/")
        or raw_mime == "application/json"
    )
    if is_document:
        if len(raw_bytes) > _MAX_DOCUMENT_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Document attachment exceeds the 10 MB limit.",
            )
        try:
            parsed = parse_document_bytes(
                raw_bytes,
                filename=payload.filename,
                content_type=payload.content_type,
            )
        except Exception as exc:  # noqa: BLE001 — reject corrupt/invalid documents cleanly
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to parse document '{payload.filename}': {exc}",
            ) from exc
        extracted_text = parsed.text
        truncated = False
        if len(extracted_text) > _MAX_EXTRACTED_CHARS:
            extracted_text = extracted_text[:_MAX_EXTRACTED_CHARS]
            truncated = True
        mime = raw_mime or _DOC_EXTENSIONS.get(ext, "application/octet-stream")
        return RunAttachmentResponse(
            id=str(uuid4()),
            kind="document",
            filename=payload.filename,
            content_type=mime,
            size_bytes=len(raw_bytes),
            data_url=None,
            extracted_text=extracted_text,
            page_count=parsed.page_count,
            truncated=truncated,
        )

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Unsupported attachment type for '{payload.filename}'.",
    )


@router.post(
    "/workflows/{workflow_id}/execute",
    response_model=ExecutionRunResponse,
    status_code=status.HTTP_201_CREATED,
)
async def execute_workflow(
    workflow_id: UUID,
    payload: ExecuteWorkflowRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> ExecutionRunResponse:
    workflow = await _load_workflow(db, ctx, workflow_id)

    run = ExecutionRun(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        workflow_id=workflow.id,
        status="running",
        input_payload=payload.input,
        started_at=datetime.now(UTC),
    )
    db.add(run)
    await db.flush()

    runtime = _build_runtime(db, ctx)
    resolved_def = await resolve_workflow_pool_nodes(db, ctx, workflow.definition)
    compiled = compile_workflow(
        resolved_def,
        runtime,
        checkpointer=_DEFAULT_CHECKPOINTER,
    )

    try:
        result = await compiled.ainvoke(payload.input, thread_id=str(run.id))
    except Exception as exc:
        run.status = "failed"
        run.error_message = str(exc)
        run.completed_at = datetime.now(UTC)
        await db.flush()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Workflow execution failed: {exc}",
        ) from exc

    run.status = result.status
    run.output_payload = result.output
    run.total_tokens = result.total_tokens
    run.estimated_cost_usd = Decimal(str(result.total_cost_usd))
    if result.status == "completed":
        run.completed_at = datetime.now(UTC)

    persisted_steps: list[RunStep] = []
    for metric in result.step_metrics:
        step = RunStep(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            run_id=run.id,
            node_id=str(metric.get("node_id", "unknown")),
            node_type=str(metric.get("node_type", "unknown")),
            status=str(metric.get("status", "completed")),
            prompt_tokens=int(metric.get("prompt_tokens", 0)),
            completion_tokens=int(metric.get("completion_tokens", 0)),
            estimated_cost_usd=Decimal(str(metric.get("estimated_cost_usd", 0.0))),
            latency_ms=metric.get("latency_ms"),
        )
        db.add(step)
        persisted_steps.append(step)

    await db.flush()
    response = ExecutionRunResponse.model_validate(run)
    response.interrupt_payload = result.interrupt_payload
    response.steps = [RunStepResponse.model_validate(s) for s in persisted_steps]
    return response


@router.post("/workflows/{workflow_id}/stream")
async def stream_workflow_execution(
    workflow_id: UUID,
    payload: ExecuteWorkflowRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> StreamingResponse:
    """Stream real-time node execution events via Server-Sent Events (SSE)."""
    workflow = await _load_workflow(db, ctx, workflow_id)

    run = ExecutionRun(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        workflow_id=workflow.id,
        status="running",
        input_payload=payload.input,
        started_at=datetime.now(UTC),
    )
    db.add(run)
    await db.flush()

    runtime = _build_runtime(db, ctx)
    resolved_def = await resolve_workflow_pool_nodes(db, ctx, workflow.definition)
    compiled = compile_workflow(
        resolved_def,
        runtime,
        checkpointer=_DEFAULT_CHECKPOINTER,
    )
    thread_id = str(run.id)

    async def event_generator() -> AsyncGenerator[str, None]:
        async for evt in compiled.astream_events(payload.input, thread_id=thread_id):
            yield _format_sse(evt["event"], evt["data"])

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/runs/{run_id}/resume", response_model=ExecutionRunResponse)
async def resume_human_approval_run(
    run_id: UUID,
    payload: ResumeRunRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> ExecutionRunResponse:
    """Resume a workflow paused at a human_approval interrupt node."""
    run = await db.scalar(
        select(ExecutionRun).where(
            ExecutionRun.id == run_id,
            ExecutionRun.tenant_id == ctx.tenant_id,
            ExecutionRun.workspace_id == ctx.workspace_id,
        )
    )
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution run not found.")
    if run.status != "waiting_for_approval":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Run is in state '{run.status}' and cannot be resumed.",
        )

    workflow = await _load_workflow(db, ctx, run.workflow_id)
    runtime = _build_runtime(db, ctx)
    resolved_def = await resolve_workflow_pool_nodes(db, ctx, workflow.definition)
    compiled = compile_workflow(
        resolved_def,
        runtime,
        checkpointer=_DEFAULT_CHECKPOINTER,
    )

    result = await compiled.aresume(
        {"action": payload.action, "edited_output": payload.edited_output},
        thread_id=str(run.id),
    )
    run.status = result.status
    run.output_payload = result.output
    run.total_tokens = result.total_tokens
    run.estimated_cost_usd = Decimal(str(result.total_cost_usd))
    if result.status == "completed":
        run.completed_at = datetime.now(UTC)

    persisted_steps: list[RunStep] = []
    for metric in result.step_metrics:
        step = RunStep(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            run_id=run.id,
            node_id=str(metric.get("node_id", "unknown")),
            node_type=str(metric.get("node_type", "unknown")),
            status=str(metric.get("status", "completed")),
            prompt_tokens=int(metric.get("prompt_tokens", 0)),
            completion_tokens=int(metric.get("completion_tokens", 0)),
            estimated_cost_usd=Decimal(str(metric.get("estimated_cost_usd", 0.0))),
            latency_ms=metric.get("latency_ms"),
        )
        db.add(step)
        persisted_steps.append(step)

    await db.flush()
    response = ExecutionRunResponse.model_validate(run)
    response.interrupt_payload = result.interrupt_payload
    response.steps = [RunStepResponse.model_validate(s) for s in persisted_steps]
    return response


@router.get("/runs", response_model=list[ExecutionRunResponse])
async def list_execution_runs(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> list[ExecutionRunResponse]:
    rows = await db.scalars(
        select(ExecutionRun)
        .where(
            ExecutionRun.tenant_id == ctx.tenant_id,
            ExecutionRun.workspace_id == ctx.workspace_id,
        )
        .order_by(ExecutionRun.created_at.desc())
        .limit(50)
    )
    return [ExecutionRunResponse.model_validate(r) for r in rows.all()]


@router.get("/runs/{run_id}", response_model=ExecutionRunResponse)
async def get_execution_run(
    run_id: UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> ExecutionRunResponse:
    run = await db.scalar(
        select(ExecutionRun).where(
            ExecutionRun.id == run_id,
            ExecutionRun.tenant_id == ctx.tenant_id,
            ExecutionRun.workspace_id == ctx.workspace_id,
        )
    )
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution run not found.")

    steps = await db.scalars(
        select(RunStep)
        .where(RunStep.run_id == run.id, RunStep.tenant_id == ctx.tenant_id)
        .order_by(RunStep.created_at.asc())
    )
    response = ExecutionRunResponse.model_validate(run)
    response.steps = [RunStepResponse.model_validate(s) for s in steps.all()]
    return response


class DevStreamRequest(BaseModel):
    definition: WorkflowDefinition
    input: dict[str, Any] = Field(default_factory=dict)


@router.post("/workflows/stream-dev")
async def stream_workflow_dev(payload: DevStreamRequest) -> StreamingResponse:
    """Local development-only live LangGraph SSE execution without PostgreSQL."""
    settings = get_settings()
    if settings.app_env != "development":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dev-only endpoint is disabled outside development.",
        )

    tid, wid = uuid4(), uuid4()
    runtime = ExecutionRuntime(
        tenant_id=tid,
        workspace_id=wid,
        tool_executor=build_tool_executor(None, tid, wid),
    )
    compiled = compile_workflow(
        payload.definition,
        runtime,
        checkpointer=_DEFAULT_CHECKPOINTER,
    )
    thread_id = str(uuid4())

    async def event_generator() -> AsyncGenerator[str, None]:
        async for evt in compiled.astream_events(payload.input, thread_id=thread_id):
            yield _format_sse(evt["event"], evt["data"])

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


class DevResumeRequest(BaseModel):
    definition: WorkflowDefinition
    thread_id: str = Field(min_length=1, max_length=128)
    action: str = "approve"
    edited_output: str | None = None


@router.post("/workflows/resume-dev")
async def resume_workflow_dev(payload: DevResumeRequest) -> dict[str, Any]:
    """Local development-only HITL resume for unsaved template runs."""
    settings = get_settings()
    if settings.app_env != "development":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dev-only endpoint is disabled outside development.",
        )

    tid, wid = uuid4(), uuid4()
    runtime = ExecutionRuntime(
        tenant_id=tid,
        workspace_id=wid,
        tool_executor=build_tool_executor(None, tid, wid),
    )
    compiled = compile_workflow(
        payload.definition,
        runtime,
        checkpointer=_DEFAULT_CHECKPOINTER,
    )
    result = await compiled.aresume(
        {"action": payload.action, "edited_output": payload.edited_output},
        thread_id=payload.thread_id,
    )
    return {
        "status": result.status,
        "thread_id": result.thread_id,
        "output": result.output,
        "interrupt_payload": result.interrupt_payload,
        "total_tokens": result.total_tokens,
        "total_cost_usd": result.total_cost_usd,
        "step_metrics": result.step_metrics,
    }
