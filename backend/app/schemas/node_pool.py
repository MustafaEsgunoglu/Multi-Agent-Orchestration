"""Schemas and config validation helpers for reusable NodePool templates."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.workflow import (
    AgentNodeData,
    HumanApprovalNodeData,
    RouterNodeData,
    SupervisorNodeData,
    ToolNodeData,
)

PoolNodeType = Literal["supervisor", "agent", "tool", "router", "human_approval"]

POOL_NODE_DATA_SCHEMAS: dict[str, type[BaseModel]] = {
    "supervisor": SupervisorNodeData,
    "agent": AgentNodeData,
    "tool": ToolNodeData,
    "router": RouterNodeData,
    "human_approval": HumanApprovalNodeData,
}


def validate_pool_node_config(
    node_type: PoolNodeType,
    config: dict[str, Any],
) -> dict[str, Any]:
    """Validate pool node config against its canonical *NodeData schema.

    Graph-local supervisor routing references (`managed_agent_ids`) are stripped
    so reusable pool templates stay independent of any single workflow graph.
    """
    schema_cls = POOL_NODE_DATA_SCHEMAS.get(node_type)
    if schema_cls is None:
        raise ValueError(f"Unsupported pool node type: '{node_type}'.")

    model = schema_cls.model_validate(config)
    dumped = model.model_dump(mode="json")
    if node_type == "supervisor":
        dumped["managed_agent_ids"] = []
    return dumped


class PoolNodeUsageInfo(BaseModel):
    workflow_id: UUID
    workflow_name: str


class PoolNodeCreateRequest(BaseModel):
    node_type: PoolNodeType
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    config: dict[str, Any]
    tags: list[str] = Field(default_factory=list, max_length=20)


class PoolNodeUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    config: dict[str, Any] | None = None
    tags: list[str] | None = Field(default=None, max_length=20)


class PoolNodeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    workspace_id: UUID
    node_type: PoolNodeType
    name: str
    description: str | None
    config: dict[str, Any]
    tags: list[str]
    version: int
    usage_count: int = 0
    used_in_workflows: list[PoolNodeUsageInfo] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
