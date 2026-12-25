"""NodePool CRUD endpoints with usage tracking, catalog indexing, and safe materialization delete."""

from __future__ import annotations

import copy
from collections import defaultdict
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import ValidationError
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import NodePool, Workflow, WorkflowNodeUsage
from app.db.rls import get_tenant_db
from app.rag.catalog import (
    ENTITY_TYPE_POOL_NODE,
    delete_catalog_entry,
    upsert_pool_node_catalog,
    upsert_workflow_catalog,
)
from app.schemas.node_pool import (
    PoolNodeCreateRequest,
    PoolNodeResponse,
    PoolNodeType,
    PoolNodeUpdateRequest,
    PoolNodeUsageInfo,
    validate_pool_node_config,
)

router = APIRouter(prefix="/node-pool", tags=["node-pool"])


async def _attach_usages(
    db: AsyncSession,
    ctx: TenantContext,
    pool_nodes: list[NodePool],
) -> list[PoolNodeResponse]:
    """Attach deduplicated workflow usage references to each PoolNodeResponse."""
    if not pool_nodes:
        return []

    pool_ids = [node.id for node in pool_nodes]
    stmt = (
        select(
            WorkflowNodeUsage.pool_node_id,
            Workflow.id,
            Workflow.name,
        )
        .join(
            Workflow,
            and_(
                Workflow.id == WorkflowNodeUsage.workflow_id,
                Workflow.tenant_id == ctx.tenant_id,
                Workflow.workspace_id == ctx.workspace_id,
            ),
        )
        .where(
            WorkflowNodeUsage.pool_node_id.in_(pool_ids),
            WorkflowNodeUsage.tenant_id == ctx.tenant_id,
            WorkflowNodeUsage.workspace_id == ctx.workspace_id,
        )
    )
    rows = (await db.execute(stmt)).all()

    usages_by_pool: dict[UUID, list[PoolNodeUsageInfo]] = defaultdict(list)
    seen_workflows_by_pool: dict[UUID, set[UUID]] = defaultdict(set)
    for pool_id, wf_id, wf_name in rows:
        if wf_id in seen_workflows_by_pool[pool_id]:
            continue
        seen_workflows_by_pool[pool_id].add(wf_id)
        usages_by_pool[pool_id].append(
            PoolNodeUsageInfo(workflow_id=wf_id, workflow_name=wf_name)
        )

    responses: list[PoolNodeResponse] = []
    for node in pool_nodes:
        usages = usages_by_pool.get(node.id, [])
        resp = PoolNodeResponse.model_validate(node)
        resp.usage_count = len(usages)
        resp.used_in_workflows = usages
        responses.append(resp)
    return responses


async def _get_pool_node_or_404(
    db: AsyncSession,
    ctx: TenantContext,
    pool_node_id: UUID,
) -> NodePool:
    node = await db.scalar(
        select(NodePool).where(
            NodePool.id == pool_node_id,
            NodePool.tenant_id == ctx.tenant_id,
            NodePool.workspace_id == ctx.workspace_id,
        )
    )
    if node is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pool node not found.")
    return node


@router.get("", response_model=list[PoolNodeResponse])
async def list_pool_nodes(
    q: str | None = Query(default=None),
    node_type: PoolNodeType | None = Query(default=None),
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> list[PoolNodeResponse]:
    """List reusable pool nodes in the workspace with optional search and type filters."""
    filters = [
        NodePool.tenant_id == ctx.tenant_id,
        NodePool.workspace_id == ctx.workspace_id,
    ]
    if node_type is not None:
        filters.append(NodePool.node_type == node_type)
    if q is not None and q.strip():
        pattern = f"%{q.strip()}%"
        filters.append(
            or_(
                NodePool.name.ilike(pattern),
                NodePool.description.ilike(pattern),
            )
        )

    rows = (
        await db.scalars(
            select(NodePool).where(*filters).order_by(NodePool.updated_at.desc())
        )
    ).all()
    return await _attach_usages(db, ctx, list(rows))


@router.post("", response_model=PoolNodeResponse, status_code=status.HTTP_201_CREATED)
async def create_pool_node(
    payload: PoolNodeCreateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> PoolNodeResponse:
    """Create a validated reusable pool node and index it in the workspace catalog."""
    try:
        validated_config = validate_pool_node_config(payload.node_type, payload.config)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    node = NodePool(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        node_type=payload.node_type,
        name=payload.name,
        description=payload.description,
        config=validated_config,
        tags=list(payload.tags),
        version=1,
    )
    db.add(node)
    await db.flush()
    await upsert_pool_node_catalog(db, ctx, node)
    return PoolNodeResponse.model_validate(node)


@router.get("/{pool_node_id}", response_model=PoolNodeResponse)
async def get_pool_node(
    pool_node_id: UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> PoolNodeResponse:
    """Retrieve a single pool node along with its referencing workflows."""
    node = await _get_pool_node_or_404(db, ctx, pool_node_id)
    return (await _attach_usages(db, ctx, [node]))[0]


@router.patch("/{pool_node_id}", response_model=PoolNodeResponse)
async def update_pool_node(
    pool_node_id: UUID,
    payload: PoolNodeUpdateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> PoolNodeResponse:
    """Update a pool node, bump its version on template changes, and re-index catalog."""
    node = await _get_pool_node_or_404(db, ctx, pool_node_id)

    version_changed = False
    if payload.name is not None:
        if payload.name != node.name:
            version_changed = True
        node.name = payload.name

    if "description" in payload.model_fields_set:
        if payload.description != node.description:
            version_changed = True
        node.description = payload.description

    if payload.tags is not None:
        node.tags = list(payload.tags)

    if payload.config is not None:
        try:
            validated_config = validate_pool_node_config(
                node.node_type,  # type: ignore[arg-type]
                payload.config,
            )
        except (ValidationError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc
        node.config = validated_config
        version_changed = True

    if version_changed:
        node.version += 1

    await db.flush()
    await upsert_pool_node_catalog(db, ctx, node)
    return (await _attach_usages(db, ctx, [node]))[0]


@router.delete("/{pool_node_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_pool_node(
    pool_node_id: UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> Response:
    """Materialize pool config into all referencing workflows before deleting the pool node."""
    node_pool = await _get_pool_node_or_404(db, ctx, pool_node_id)

    usage_wf_ids = list(
        (
            await db.scalars(
                select(WorkflowNodeUsage.workflow_id)
                .where(
                    WorkflowNodeUsage.pool_node_id == pool_node_id,
                    WorkflowNodeUsage.tenant_id == ctx.tenant_id,
                    WorkflowNodeUsage.workspace_id == ctx.workspace_id,
                )
                .distinct()
            )
        ).all()
    )

    if usage_wf_ids:
        referencing_workflows = list(
            (
                await db.scalars(
                    select(Workflow).where(
                        Workflow.id.in_(usage_wf_ids),
                        Workflow.tenant_id == ctx.tenant_id,
                        Workflow.workspace_id == ctx.workspace_id,
                    )
                )
            ).all()
        )
        pool_id_str = str(pool_node_id)
        for workflow in referencing_workflows:
            new_def = copy.deepcopy(dict(workflow.definition or {}))
            for wf_node in new_def.get("nodes", []):
                if wf_node.get("pool_node_id") == pool_id_str:
                    existing_data = dict(wf_node.get("data") or {})
                    merged_data = {**existing_data, **(node_pool.config or {})}
                    if wf_node.get("type") == "supervisor":
                        merged_data["managed_agent_ids"] = list(
                            existing_data.get("managed_agent_ids") or []
                        )
                    wf_node["data"] = merged_data
                    wf_node["pool_node_id"] = None
            workflow.definition = new_def
            await upsert_workflow_catalog(db, ctx, workflow)

    await delete_catalog_entry(db, ctx, ENTITY_TYPE_POOL_NODE, pool_node_id)
    await db.execute(
        delete(WorkflowNodeUsage).where(
            WorkflowNodeUsage.pool_node_id == pool_node_id,
            WorkflowNodeUsage.tenant_id == ctx.tenant_id,
            WorkflowNodeUsage.workspace_id == ctx.workspace_id,
        )
    )
    await db.delete(node_pool)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
