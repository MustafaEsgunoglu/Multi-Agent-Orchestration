"""Prompt-to-Workflow AI Copilot endpoint."""

from __future__ import annotations

import logging
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import decrypt_secret
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import ApiKey, KnowledgeCollection, McpServer, NodePool, OAuthConnection
from app.db.rls import get_tenant_db
from app.engine.copilot import (
    AvailableMcpServer,
    AvailableOAuthConnection,
    CopilotGenerationError,
    CopilotResult,
    generate_workflow_from_prompt,
)
from app.rag.catalog import ensure_catalog_synced, search_catalog
from app.schemas.workflow import WorkflowDefinition

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/copilot", tags=["copilot"])


class ReusedWorkflowSummary(BaseModel):
    id: UUID
    name: str
    description: str | None = None


class ReusedPoolNodeSummary(BaseModel):
    pool_node_id: UUID
    canvas_node_id: str
    name: str
    node_type: str


class CopilotGenerateRequest(BaseModel):
    prompt: str = Field(min_length=5, max_length=4000)
    provider: Literal[
        "openai", "anthropic", "google", "groq", "mistral", "openrouter", "deepseek", "custom"
    ] = "deepseek"
    model: str = Field(default="deepseek-chat", min_length=1, max_length=120)
    api_key_id: UUID | None = None
    existing_workflow: WorkflowDefinition | None = None
    force_new: bool = False
    current_workflow_id: UUID | None = None


class CopilotGenerateResponse(BaseModel):
    action: Literal["reuse_workflow", "generate_workflow"] = "generate_workflow"
    workflow: WorkflowDefinition | None = None
    explanation: str
    reused_workflow: ReusedWorkflowSummary | None = None
    reused_pool_nodes: list[ReusedPoolNodeSummary] = Field(default_factory=list)
    attempts: int
    total_tokens: int
    estimated_cost_usd: float


def _to_response(result: CopilotResult) -> CopilotGenerateResponse:
    return CopilotGenerateResponse(
        action=result.action,
        workflow=result.workflow,
        explanation=result.explanation,
        reused_workflow=(
            ReusedWorkflowSummary(
                id=result.reused_workflow.id,
                name=result.reused_workflow.name,
                description=result.reused_workflow.description,
            )
            if result.reused_workflow is not None
            else None
        ),
        reused_pool_nodes=[
            ReusedPoolNodeSummary(
                pool_node_id=item.pool_node_id,
                canvas_node_id=item.canvas_node_id,
                name=item.name,
                node_type=item.node_type,
            )
            for item in result.reused_pool_nodes
        ],
        attempts=result.attempts,
        total_tokens=result.total_tokens,
        estimated_cost_usd=result.estimated_cost_usd,
    )


@router.post("/generate", response_model=CopilotGenerateResponse)
async def generate_workflow(
    payload: CopilotGenerateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> CopilotGenerateResponse:
    api_key_plain: str | None = None
    if payload.api_key_id is not None:
        key_rec = await db.scalar(
            select(ApiKey).where(
                ApiKey.id == payload.api_key_id,
                ApiKey.tenant_id == ctx.tenant_id,
                ApiKey.workspace_id == ctx.workspace_id,
            )
        )
        if key_rec is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found.")
        api_key_plain = decrypt_secret(key_rec.encrypted_key, aad=str(ctx.tenant_id))

    await ensure_catalog_synced(db, ctx)
    catalog = await search_catalog(
        db,
        ctx,
        payload.prompt,
        exclude_workflow_id=payload.current_workflow_id,
    )

    pool_node_ids = [m.entity_id for m in catalog.pool_nodes]
    pool_nodes_by_id: dict[UUID, NodePool] = {}
    if pool_node_ids:
        pool_rows = (
            (
                await db.execute(
                    select(NodePool).where(
                        NodePool.id.in_(pool_node_ids),
                        NodePool.tenant_id == ctx.tenant_id,
                        NodePool.workspace_id == ctx.workspace_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        pool_nodes_by_id = {row.id: row for row in pool_rows}

    mcp_rows = (
        (
            await db.execute(
                select(McpServer).where(
                    McpServer.tenant_id == ctx.tenant_id,
                    McpServer.workspace_id == ctx.workspace_id,
                    McpServer.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    available_mcp_servers = [
        AvailableMcpServer(
            id=row.id,
            name=row.name,
            transport=row.transport,
            has_oauth=row.oauth_connection_id is not None,
        )
        for row in mcp_rows
    ]

    oauth_rows = (
        (
            await db.execute(
                select(OAuthConnection).where(
                    OAuthConnection.tenant_id == ctx.tenant_id,
                    OAuthConnection.workspace_id == ctx.workspace_id,
                )
            )
        )
        .scalars()
        .all()
    )
    available_oauth_connections = [
        AvailableOAuthConnection(
            id=row.id,
            name=row.name,
            provider=row.provider,
            status=row.status,
            scopes=tuple(row.scopes or ()),
        )
        for row in oauth_rows
    ]

    api_key_id_rows = (
        (
            await db.execute(
                select(ApiKey.id).where(
                    ApiKey.tenant_id == ctx.tenant_id,
                    ApiKey.workspace_id == ctx.workspace_id,
                )
            )
        )
        .scalars()
        .all()
    )
    valid_api_key_ids = {str(kid) for kid in api_key_id_rows}

    collection_id_rows = (
        (
            await db.execute(
                select(KnowledgeCollection.id).where(
                    KnowledgeCollection.tenant_id == ctx.tenant_id,
                    KnowledgeCollection.workspace_id == ctx.workspace_id,
                )
            )
        )
        .scalars()
        .all()
    )
    valid_collection_ids = {str(cid) for cid in collection_id_rows}

    try:
        result = await generate_workflow_from_prompt(
            payload.prompt,
            provider=payload.provider,
            model=payload.model,
            api_key=api_key_plain,
            existing_workflow=payload.existing_workflow,
            catalog_workflows=catalog.workflows,
            catalog_pool_nodes=catalog.pool_nodes,
            pool_nodes_by_id=pool_nodes_by_id,
            available_mcp_servers=available_mcp_servers,
            available_oauth_connections=available_oauth_connections,
            valid_api_key_ids=valid_api_key_ids,
            valid_collection_ids=valid_collection_ids,
            force_new=payload.force_new,
        )
    except CopilotGenerationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:  # noqa: BLE001 — unhandled 500s lack CORS headers ("Failed to fetch")
        # Provider errors may echo credentials: expose and log only the error type.
        logger.error("Copilot LLM call failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Copilot LLM call failed ({type(exc).__name__}). Check the provider, API key and backend packages.",
        ) from None

    return _to_response(result)


@router.post("/generate-dev", response_model=CopilotGenerateResponse)
async def generate_workflow_dev(payload: CopilotGenerateRequest) -> CopilotGenerateResponse:
    """Local development-only Copilot endpoint using configured env provider key."""
    settings = get_settings()
    if settings.app_env != "development":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dev-only endpoint is disabled outside development.",
        )
    api_key_plain = settings.deepseek_api_key if payload.provider == "deepseek" else None
    try:
        result = await generate_workflow_from_prompt(
            payload.prompt,
            provider=payload.provider,
            model=payload.model,
            api_key=api_key_plain,
            existing_workflow=payload.existing_workflow,
            catalog_workflows=[],
            catalog_pool_nodes=[],
            pool_nodes_by_id={},
            force_new=payload.force_new,
        )
    except CopilotGenerationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:  # noqa: BLE001 — avoid leaking secrets in error responses
        logger.error("Copilot dev generation failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Copilot generation failed ({type(exc).__name__}).",
        ) from None

    return _to_response(result)
