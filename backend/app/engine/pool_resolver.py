"""Live NodePool resolver and workflow-node usage synchronization."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant import TenantContext
from app.db.models import NodePool, WorkflowNodeUsage
from app.schemas.workflow import WorkflowDefinition


async def resolve_workflow_pool_nodes(
    db: AsyncSession,
    ctx: TenantContext,
    definition: WorkflowDefinition | dict[str, Any],
) -> WorkflowDefinition:
    """Overlay live NodePool configs onto workflow nodes linked via pool_node_id.

    Falls back gracefully to each node's local snapshot when a pool entry is
    missing or has a mismatched node_type, clearing `pool_node_id` in place.
    Supervisor nodes preserve their graph-local `managed_agent_ids`.
    """
    wf_def = (
        definition.model_copy(deep=True)
        if isinstance(definition, WorkflowDefinition)
        else WorkflowDefinition.model_validate(definition)
    )

    pool_ids = {node.pool_node_id for node in wf_def.nodes if node.pool_node_id is not None}
    if not pool_ids:
        return wf_def

    stmt = select(NodePool).where(
        NodePool.id.in_(pool_ids),
        NodePool.tenant_id == ctx.tenant_id,
        NodePool.workspace_id == ctx.workspace_id,
    )
    result = await db.execute(stmt)
    pool_by_id = {row.id: row for row in result.scalars().all()}

    for node in wf_def.nodes:
        if node.pool_node_id is None:
            continue

        pool_node = pool_by_id.get(node.pool_node_id)
        if pool_node is not None and pool_node.node_type == node.type:
            existing_data = node.data.model_dump()
            merged_data = {**existing_data, **(pool_node.config or {})}
            if node.type == "supervisor":
                merged_data["managed_agent_ids"] = list(node.data.managed_agent_ids)
            node.data = node.data.__class__.model_validate(merged_data)
        else:
            node.pool_node_id = None

    return wf_def


async def sync_workflow_node_usages(
    db: AsyncSession,
    ctx: TenantContext,
    workflow_id: UUID,
    definition: WorkflowDefinition,
) -> None:
    """Replace WorkflowNodeUsage rows for a workflow from its current nodes."""
    await db.execute(
        delete(WorkflowNodeUsage).where(
            WorkflowNodeUsage.workflow_id == workflow_id,
            WorkflowNodeUsage.tenant_id == ctx.tenant_id,
            WorkflowNodeUsage.workspace_id == ctx.workspace_id,
        )
    )

    candidate_pool_ids = {
        node.pool_node_id for node in definition.nodes if node.pool_node_id is not None
    }
    if candidate_pool_ids:
        stmt = select(NodePool.id).where(
            NodePool.id.in_(candidate_pool_ids),
            NodePool.tenant_id == ctx.tenant_id,
            NodePool.workspace_id == ctx.workspace_id,
        )
        result = await db.execute(stmt)
        valid_pool_ids = set(result.scalars().all())

        for node in definition.nodes:
            if node.pool_node_id is not None and node.pool_node_id in valid_pool_ids:
                db.add(
                    WorkflowNodeUsage(
                        tenant_id=ctx.tenant_id,
                        workspace_id=ctx.workspace_id,
                        workflow_id=workflow_id,
                        pool_node_id=node.pool_node_id,
                        canvas_node_id=node.id,
                    )
                )

    await db.flush()
