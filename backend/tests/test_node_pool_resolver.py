"""Tests for canonical WorkflowDefinition pool_node_id, NodePool schemas, and live resolver."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.sql.dml import Delete
from sqlalchemy.sql.selectable import Select

from app.core.tenant import TenantContext
from app.db.models import WorkflowNodeUsage
from app.engine.pool_resolver import (
    resolve_many_workflow_pool_nodes,
    resolve_workflow_pool_nodes,
    sync_workflow_node_usages,
)
from app.schemas.node_pool import (
    POOL_NODE_DATA_SCHEMAS,
    PoolNodeCreateRequest,
    PoolNodeResponse,
    PoolNodeUpdateRequest,
    validate_pool_node_config,
)
from app.schemas.workflow import WorkflowDefinition


class _FakeScalarResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return list(self._items)


class _FakeExecuteResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def scalars(self) -> _FakeScalarResult:
        return _FakeScalarResult(self._items)

    def all(self) -> list[Any]:
        return list(self._items)


class FakeAsyncSession:
    """Minimal AsyncSession test double verifying tenant-scoped queries and DML."""

    def __init__(self, pool_nodes: list[SimpleNamespace] | None = None) -> None:
        self.pool_nodes = list(pool_nodes or [])
        self.executed_statements: list[Any] = []
        self.added: list[Any] = []
        self.flushed: bool = False
        self.deleted_usages: list[tuple[UUID, UUID, UUID]] = []

    async def execute(self, stmt: Any) -> _FakeExecuteResult:
        self.executed_statements.append(stmt)
        if isinstance(stmt, Delete):
            return _FakeExecuteResult([])

        if isinstance(stmt, Select):
            # Extract bound parameters to simulate tenant/workspace/id filtering
            compiled = stmt.compile()
            params = compiled.params
            tenant_val = next((v for k, v in params.items() if "tenant_id" in k), None)
            workspace_val = next((v for k, v in params.items() if "workspace_id" in k), None)
            id_vals = next((v for k, v in params.items() if "id_" in k and isinstance(v, (list, tuple, set))), None)

            matched = []
            for row in self.pool_nodes:
                if tenant_val is not None and row.tenant_id != tenant_val:
                    continue
                if workspace_val is not None and row.workspace_id != workspace_val:
                    continue
                if id_vals is not None and row.id not in id_vals:
                    continue
                matched.append(row)

            # Handle select(NodePool.id, NodePool.node_type), select(NodePool.id), vs select(NodePool)
            cols = list(stmt.selected_columns)
            if len(cols) == 2 and [c.name for c in cols] == ["id", "node_type"]:
                return _FakeExecuteResult([(r.id, r.node_type) for r in matched])
            if len(cols) == 1 and cols[0].name == "id":
                return _FakeExecuteResult([r.id for r in matched])
            return _FakeExecuteResult(matched)

        return _FakeExecuteResult([])

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        self.flushed = True


def _make_ctx() -> TenantContext:
    return TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )


def _sample_workflow_dict(
    *,
    sup_pool_id: UUID | None = None,
    agent_pool_id: UUID | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "nodes": [
            {
                "id": "start_1",
                "type": "start",
                "position": {"x": 0, "y": 0},
                "data": {"label": "Start"},
            },
            {
                "id": "sup_1",
                "type": "supervisor",
                "position": {"x": 200, "y": 0},
                "pool_node_id": str(sup_pool_id) if sup_pool_id else None,
                "data": {
                    "label": "Snapshot Supervisor",
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "system_prompt": "Snapshot supervisor prompt",
                    "managed_agent_ids": ["agent_1"],
                },
            },
            {
                "id": "agent_1",
                "type": "agent",
                "position": {"x": 400, "y": 0},
                "pool_node_id": str(agent_pool_id) if agent_pool_id else None,
                "data": {
                    "label": "Snapshot Agent",
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "system_prompt": "Snapshot agent prompt",
                    "rag_enabled": False,
                },
            },
            {
                "id": "end_1",
                "type": "end",
                "position": {"x": 600, "y": 0},
                "data": {"label": "End"},
            },
        ],
        "edges": [
            {"id": "e1", "source": "start_1", "target": "sup_1"},
            {"id": "e2", "source": "sup_1", "target": "agent_1"},
            {"id": "e3", "source": "agent_1", "target": "end_1"},
        ],
    }


def test_workflow_definition_accepts_optional_pool_node_id_and_preserves_on_dump() -> None:
    pool_id = uuid4()
    raw = _sample_workflow_dict(agent_pool_id=pool_id)
    wf = WorkflowDefinition.model_validate(raw)

    nodes_by_id = {n.id: n for n in wf.nodes}
    assert nodes_by_id["start_1"].pool_node_id is None
    assert nodes_by_id["sup_1"].pool_node_id is None
    assert nodes_by_id["agent_1"].pool_node_id == pool_id

    dumped = wf.model_dump(mode="json")
    dumped_by_id = {n["id"]: n for n in dumped["nodes"]}
    assert dumped_by_id["agent_1"]["pool_node_id"] == str(pool_id)
    assert dumped_by_id["sup_1"]["pool_node_id"] is None


def test_validate_pool_node_config_for_all_reusable_types() -> None:
    assert set(POOL_NODE_DATA_SCHEMAS.keys()) == {
        "supervisor",
        "agent",
        "tool",
        "router",
        "human_approval",
    }

    sup_cfg = validate_pool_node_config(
        "supervisor",
        {
            "label": "Pool Supervisor",
            "provider": "openai",
            "model": "gpt-4o",
            "managed_agent_ids": ["local_a", "local_b"],
        },
    )
    assert sup_cfg["label"] == "Pool Supervisor"
    assert sup_cfg["managed_agent_ids"] == []

    agent_cfg = validate_pool_node_config(
        "agent",
        {"label": "Researcher", "rag_enabled": True, "rag_top_k": 8},
    )
    assert agent_cfg["label"] == "Researcher"
    assert agent_cfg["rag_enabled"] is True
    assert agent_cfg["rag_top_k"] == 8

    tool_cfg = validate_pool_node_config(
        "tool",
        {"label": "HTTP Fetch", "tool_kind": "http"},
    )
    assert tool_cfg["tool_kind"] == "http"

    router_cfg = validate_pool_node_config(
        "router",
        {"label": "Intent Router", "mode": "llm"},
    )
    assert router_cfg["mode"] == "llm"

    hitl_cfg = validate_pool_node_config(
        "human_approval",
        {"label": "Compliance Gate", "timeout_seconds": 3600},
    )
    assert hitl_cfg["timeout_seconds"] == 3600


@pytest.mark.parametrize("bad_type", ["start", "end", "unknown"])
def test_validate_pool_node_config_rejects_non_poolable_types(bad_type: str) -> None:
    with pytest.raises((ValueError, ValidationError)):
        validate_pool_node_config(bad_type, {"label": "Not Poolable"})  # type: ignore[arg-type]


def test_pool_node_request_and_response_schemas() -> None:
    create_req = PoolNodeCreateRequest(
        node_type="agent",
        name="SEO Writer",
        description="Writes blog posts",
        config={"label": "SEO Writer", "provider": "openai", "model": "gpt-4o-mini"},
        tags=["marketing", "seo"],
    )
    assert create_req.node_type == "agent"

    with pytest.raises(ValidationError):
        PoolNodeCreateRequest(
            node_type="start",  # type: ignore[arg-type]
            name="Bad",
            config={"label": "Start"},
        )

    update_req = PoolNodeUpdateRequest(name="Updated Writer")
    assert update_req.config is None

    now = datetime.now(UTC)
    resp = PoolNodeResponse(
        id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        node_type="agent",
        name="SEO Writer",
        description=None,
        config={"label": "SEO Writer"},
        tags=["seo"],
        version=1,
        created_at=now,
        updated_at=now,
    )
    assert resp.usage_count == 0
    assert resp.used_in_workflows == []


@pytest.mark.asyncio
async def test_resolve_workflow_pool_nodes_returns_without_db_when_no_pool_ids() -> None:
    ctx = _make_ctx()
    db = FakeAsyncSession()
    raw = _sample_workflow_dict()

    resolved = await resolve_workflow_pool_nodes(db, ctx, raw)  # type: ignore[arg-type]
    assert isinstance(resolved, WorkflowDefinition)
    assert db.executed_statements == []


@pytest.mark.asyncio
async def test_resolve_workflow_pool_nodes_overlays_live_config_and_preserves_supervisor_managed_ids() -> None:
    ctx = _make_ctx()
    sup_pool_id = uuid4()
    agent_pool_id = uuid4()

    pool_rows = [
        SimpleNamespace(
            id=sup_pool_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            node_type="supervisor",
            config={
                "label": "Live Supervisor",
                "provider": "anthropic",
                "model": "claude-3-5-sonnet-20241022",
                "system_prompt": "Live supervisor prompt",
                "routing_strategy": "round_robin",
                "managed_agent_ids": [],
            },
        ),
        SimpleNamespace(
            id=agent_pool_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            node_type="agent",
            config={
                "label": "Live Agent",
                "provider": "openai",
                "model": "gpt-4o",
                "system_prompt": "Live agent prompt",
                "rag_enabled": True,
                "rag_top_k": 10,
            },
        ),
    ]
    db = FakeAsyncSession(pool_nodes=pool_rows)
    raw = _sample_workflow_dict(sup_pool_id=sup_pool_id, agent_pool_id=agent_pool_id)

    resolved = await resolve_workflow_pool_nodes(db, ctx, raw)  # type: ignore[arg-type]
    by_id = {n.id: n for n in resolved.nodes}

    sup_node = by_id["sup_1"]
    assert sup_node.pool_node_id == sup_pool_id
    assert sup_node.data.label == "Live Supervisor"
    assert sup_node.data.provider == "anthropic"
    assert sup_node.data.routing_strategy == "round_robin"
    assert sup_node.data.managed_agent_ids == ["agent_1"]

    agent_node = by_id["agent_1"]
    assert agent_node.pool_node_id == agent_pool_id
    assert agent_node.data.label == "Live Agent"
    assert agent_node.data.model == "gpt-4o"
    assert agent_node.data.rag_enabled is True
    assert agent_node.data.rag_top_k == 10


@pytest.mark.asyncio
async def test_resolve_workflow_pool_nodes_clears_missing_mismatched_and_other_tenant_pool_ids() -> None:
    ctx = _make_ctx()
    missing_pool_id = uuid4()
    mismatched_pool_id = uuid4()
    other_tenant_pool_id = uuid4()

    pool_rows = [
        SimpleNamespace(
            id=mismatched_pool_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            node_type="tool",  # mismatched: node is supervisor
            config={"label": "Wrong Type Tool", "tool_kind": "http"},
        ),
        SimpleNamespace(
            id=other_tenant_pool_id,
            tenant_id=uuid4(),  # different tenant
            workspace_id=ctx.workspace_id,
            node_type="agent",
            config={"label": "Leaked Agent"},
        ),
    ]
    db = FakeAsyncSession(pool_nodes=pool_rows)

    wf_missing = WorkflowDefinition.model_validate(
        _sample_workflow_dict(sup_pool_id=mismatched_pool_id, agent_pool_id=missing_pool_id)
    )
    resolved = await resolve_workflow_pool_nodes(db, ctx, wf_missing)  # type: ignore[arg-type]
    by_id = {n.id: n for n in resolved.nodes}

    assert by_id["sup_1"].pool_node_id is None
    assert by_id["sup_1"].data.label == "Snapshot Supervisor"
    assert by_id["agent_1"].pool_node_id is None
    assert by_id["agent_1"].data.label == "Snapshot Agent"

    wf_cross_tenant = WorkflowDefinition.model_validate(
        _sample_workflow_dict(agent_pool_id=other_tenant_pool_id)
    )
    resolved_ct = await resolve_workflow_pool_nodes(db, ctx, wf_cross_tenant)  # type: ignore[arg-type]
    ct_by_id = {n.id: n for n in resolved_ct.nodes}
    assert ct_by_id["agent_1"].pool_node_id is None
    assert ct_by_id["agent_1"].data.label == "Snapshot Agent"


@pytest.mark.asyncio
async def test_sync_workflow_node_usages_replaces_usages_only_for_valid_tenant_pool_nodes() -> None:
    ctx = _make_ctx()
    workflow_id = uuid4()
    valid_pool_id = uuid4()
    missing_pool_id = uuid4()

    pool_rows = [
        SimpleNamespace(
            id=valid_pool_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            node_type="agent",
            config={"label": "Valid Pool Agent"},
        ),
        SimpleNamespace(
            id=missing_pool_id,
            tenant_id=uuid4(),  # belongs to another tenant
            workspace_id=ctx.workspace_id,
            node_type="supervisor",
            config={"label": "Other Tenant Sup"},
        ),
    ]
    db = FakeAsyncSession(pool_nodes=pool_rows)
    wf_def = WorkflowDefinition.model_validate(
        _sample_workflow_dict(sup_pool_id=missing_pool_id, agent_pool_id=valid_pool_id)
    )

    await sync_workflow_node_usages(db, ctx, workflow_id, wf_def)  # type: ignore[arg-type]

    assert any(isinstance(s, Delete) for s in db.executed_statements)
    assert db.flushed is True
    assert len(db.added) == 1
    usage = db.added[0]
    assert isinstance(usage, WorkflowNodeUsage)
    assert usage.tenant_id == ctx.tenant_id
    assert usage.workspace_id == ctx.workspace_id
    assert usage.workflow_id == workflow_id
    assert usage.pool_node_id == valid_pool_id
    assert usage.canvas_node_id == "agent_1"


@pytest.mark.asyncio
async def test_resolve_many_workflow_pool_nodes_batches_into_single_query() -> None:
    ctx = _make_ctx()
    pool_id = uuid4()
    pool_rows = [
        SimpleNamespace(
            id=pool_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            node_type="agent",
            config={"label": "Batched Pool Agent"},
        )
    ]
    db = FakeAsyncSession(pool_nodes=pool_rows)
    wf1 = _sample_workflow_dict(agent_pool_id=pool_id)
    wf2 = _sample_workflow_dict(agent_pool_id=pool_id)

    resolved_list = await resolve_many_workflow_pool_nodes(db, ctx, [wf1, wf2])  # type: ignore[arg-type]

    assert len(resolved_list) == 2
    assert len(db.executed_statements) == 1
    for wf in resolved_list:
        agent = next(n for n in wf.nodes if n.id == "agent_1")
        assert agent.data.label == "Batched Pool Agent"


@pytest.mark.asyncio
async def test_sync_workflow_node_usages_is_new_skips_delete_query() -> None:
    ctx = _make_ctx()
    workflow_id = uuid4()
    valid_pool_id = uuid4()
    db = FakeAsyncSession(
        pool_nodes=[
            SimpleNamespace(
                id=valid_pool_id,
                tenant_id=ctx.tenant_id,
                workspace_id=ctx.workspace_id,
                node_type="agent",
                config={"label": "New WF Agent"},
            )
        ]
    )
    wf_def = WorkflowDefinition.model_validate(_sample_workflow_dict(agent_pool_id=valid_pool_id))

    await sync_workflow_node_usages(db, ctx, workflow_id, wf_def, is_new=True)  # type: ignore[arg-type]

    assert not any(isinstance(s, Delete) for s in db.executed_statements)
    assert db.flushed is True
    assert len(db.added) == 1
