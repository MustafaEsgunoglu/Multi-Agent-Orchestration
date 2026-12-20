"""Tests for reuse-first, pool-aware AI Copilot engine and endpoint."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.sql.selectable import Select

from app.api.v1 import copilot as copilot_api
from app.core.config import Settings
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import NodePool
from app.db.rls import get_tenant_db
from app.engine.copilot import (
    ReusedPoolNodeInfo,
    ReusedWorkflowInfo,
    generate_workflow_from_prompt,
)
from app.engine.llm import LLMCallResult
from app.main import app as fastapi_app
from app.rag.catalog import CatalogMatch, CatalogSearchResult


class RecordingFakeLLM:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[list[dict[str, str]]] = []

    async def acomplete(
        self,
        *,
        provider: str,
        model: str,
        messages: list[dict[str, str]],
        api_key: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LLMCallResult:
        self.calls.append([dict(m) for m in messages])
        content = self._responses.pop(0)
        return LLMCallResult(
            content=content,
            model=f"{provider}/{model}",
            prompt_tokens=120,
            completion_tokens=80,
            total_tokens=200,
            estimated_cost_usd=0.0005,
        )


class _FakeScalarSeq:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return list(self._items)

    def first(self) -> Any | None:
        return self._items[0] if self._items else None


class _FakeExecResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def scalars(self) -> _FakeScalarSeq:
        return _FakeScalarSeq(self._items)

    def scalar(self) -> Any | None:
        return self._items[0] if self._items else None


class FakePoolOnlySession:
    """Minimal AsyncSession double verifying tenant/workspace-scoped NodePool lookups."""

    def __init__(self, pool_nodes: list[NodePool]) -> None:
        self.pool_nodes = list(pool_nodes)
        self.executed_statements: list[Any] = []

    async def scalar(self, stmt: Any) -> Any | None:
        return (await self.execute(stmt)).scalar()

    async def execute(self, stmt: Any) -> _FakeExecResult:
        self.executed_statements.append(stmt)
        if not isinstance(stmt, Select):
            return _FakeExecResult([])

        if stmt.column_descriptions[0].get("entity") is not NodePool:
            return _FakeExecResult([])

        compiled = stmt.compile()
        params = compiled.params
        tenant_val = next((v for k, v in params.items() if "tenant_id" in k), None)
        workspace_val = next((v for k, v in params.items() if "workspace_id" in k), None)
        id_vals = next(
            (v for k, v in params.items() if "id_" in k and isinstance(v, (list, tuple, set))),
            None,
        )

        matched: list[NodePool] = []
        for row in self.pool_nodes:
            if tenant_val is not None and row.tenant_id != tenant_val:
                continue
            if workspace_val is not None and row.workspace_id != workspace_val:
                continue
            if id_vals is not None and row.id not in id_vals:
                continue
            matched.append(row)
        return _FakeExecResult(matched)


def _make_ctx() -> TenantContext:
    return TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )


def _workflow_match(wf_id: UUID, name: str, description: str | None = None) -> CatalogMatch:
    desc_line = f"\nDescription: {description}" if description else ""
    return CatalogMatch(
        entity_type="workflow",
        entity_id=wf_id,
        title=name,
        summary_text=f"Workflow: {name}{desc_line}\nNodes:\n- [s] (start) Start\n- [e] (end) End",
        metadata={"node_count": 2, "node_types": ["end", "start"]},
        score=0.95,
    )


def _pool_match(pool_id: UUID, name: str, node_type: str) -> CatalogMatch:
    return CatalogMatch(
        entity_type="pool_node",
        entity_id=pool_id,
        title=name,
        summary_text=f"Name: {name}\nType: {node_type}",
        metadata={"node_type": node_type, "tags": ["support"], "version": 1},
        score=0.88,
    )


def _minimal_workflow_dict() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "execution_config": {"recursion_limit": 25, "timeout_seconds": 300},
        "nodes": [
            {"id": "s", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {"id": "e", "type": "end", "position": {"x": 240, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [{"id": "e1", "source": "s", "target": "e"}],
    }


@pytest.mark.asyncio
async def test_copilot_reuses_existing_catalog_workflow_when_matched() -> None:
    wf_id = uuid4()
    pool_id = uuid4()
    llm = RecordingFakeLLM(
        [
            json.dumps(
                {
                    "action": "reuse_workflow",
                    "reused_workflow_id": str(wf_id),
                    "explanation": "Reusing existing Customer Support Triage workflow.",
                }
            )
        ]
    )

    result = await generate_workflow_from_prompt(
        "Build a customer support triage workflow",
        llm_client=llm,
        catalog_workflows=[
            _workflow_match(wf_id, "Customer Support Triage", "Triages inbound support tickets")
        ],
        catalog_pool_nodes=[_pool_match(pool_id, "Billing Agent", "agent")],
        force_new=False,
    )

    assert result.action == "reuse_workflow"
    assert result.workflow is None
    assert result.reused_workflow == ReusedWorkflowInfo(
        id=wf_id,
        name="Customer Support Triage",
        description="Triages inbound support tickets",
    )
    assert result.reused_pool_nodes == []
    assert result.attempts == 1
    assert result.total_tokens == 200

    system_msg = llm.calls[0][0]["content"]
    user_msg = llm.calls[0][1]["content"]
    assert "reuse_workflow" in system_msg
    assert "Available Existing Workflows" in user_msg
    assert str(wf_id) in user_msg
    assert "Available Pool Nodes" in user_msg
    assert str(pool_id) in user_msg


@pytest.mark.asyncio
async def test_copilot_retries_on_hallucinated_reused_workflow_id() -> None:
    valid_wf_id = uuid4()
    hallucinated_wf_id = uuid4()
    llm = RecordingFakeLLM(
        [
            json.dumps(
                {
                    "action": "reuse_workflow",
                    "reused_workflow_id": str(hallucinated_wf_id),
                    "explanation": "Picked unknown workflow",
                }
            ),
            json.dumps(
                {
                    "action": "reuse_workflow",
                    "reused_workflow_id": str(valid_wf_id),
                    "explanation": "Corrected to catalog workflow",
                }
            ),
        ]
    )

    result = await generate_workflow_from_prompt(
        "Triage customer issues",
        llm_client=llm,
        catalog_workflows=[_workflow_match(valid_wf_id, "Support Triage")],
        force_new=False,
    )

    assert result.attempts == 2
    assert result.action == "reuse_workflow"
    assert result.reused_workflow is not None
    assert result.reused_workflow.id == valid_wf_id
    assert result.total_tokens == 400


@pytest.mark.asyncio
async def test_copilot_retries_when_reuse_workflow_returned_with_force_new() -> None:
    wf_id = uuid4()
    llm = RecordingFakeLLM(
        [
            json.dumps(
                {
                    "action": "reuse_workflow",
                    "reused_workflow_id": str(wf_id),
                    "explanation": "Tried reusing despite force_new",
                }
            ),
            json.dumps(
                {
                    "action": "generate_workflow",
                    "explanation": "Generated fresh workflow as requested",
                    "workflow": _minimal_workflow_dict(),
                }
            ),
        ]
    )

    result = await generate_workflow_from_prompt(
        "Create a brand new workflow",
        llm_client=llm,
        catalog_workflows=[_workflow_match(wf_id, "Existing Flow")],
        force_new=True,
    )

    assert result.attempts == 2
    assert result.action == "generate_workflow"
    assert result.workflow is not None
    assert result.reused_workflow is None
    assert "Available Existing Workflows" not in llm.calls[0][1]["content"]


@pytest.mark.asyncio
async def test_copilot_hydrates_pool_nodes_and_strips_invalid_or_mismatched_pool_ids() -> None:
    sup_pool_id = uuid4()
    agent_pool_id = uuid4()
    tool_pool_id = uuid4()
    hallucinated_pool_id = uuid4()

    pool_nodes_by_id: dict[UUID, Any] = {
        sup_pool_id: SimpleNamespace(
            id=sup_pool_id,
            node_type="supervisor",
            name="Triage Lead",
            config={
                "label": "Triage Lead",
                "provider": "openai",
                "model": "gpt-4o",
                "system_prompt": "Canonical supervisor prompt",
                "routing_strategy": "round_robin",
                "managed_agent_ids": [],
            },
        ),
        agent_pool_id: SimpleNamespace(
            id=agent_pool_id,
            node_type="agent",
            name="Billing Specialist",
            config={
                "label": "Billing Specialist",
                "provider": "anthropic",
                "model": "claude-3-5-sonnet-latest",
                "system_prompt": "Canonical billing prompt",
                "rag_enabled": True,
                "rag_top_k": 7,
            },
        ),
        tool_pool_id: SimpleNamespace(
            id=tool_pool_id,
            node_type="tool",
            name="CRM Lookup Tool",
            config={"label": "CRM Lookup Tool", "tool_kind": "mcp"},
        ),
    }

    generated_payload = {
        "action": "generate_workflow",
        "explanation": "Composed workflow reusing Triage Lead and Billing Specialist.",
        "workflow": {
            "schema_version": "1.0",
            "execution_config": {"recursion_limit": 25, "timeout_seconds": 300},
            "nodes": [
                {"id": "s", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
                {
                    "id": "sup_1",
                    "type": "supervisor",
                    "position": {"x": 240, "y": 0},
                    "pool_node_id": str(sup_pool_id),
                    "data": {
                        "label": "Draft Sup",
                        "system_prompt": "Draft supervisor prompt",
                        "managed_agent_ids": ["agent_1", "agent_2", "agent_3"],
                    },
                },
                {
                    "id": "agent_1",
                    "type": "agent",
                    "position": {"x": 480, "y": -140},
                    "pool_node_id": str(agent_pool_id),
                    "data": {"label": "Draft Agent", "system_prompt": "Draft agent prompt"},
                },
                {
                    "id": "agent_2",
                    "type": "agent",
                    "position": {"x": 480, "y": 0},
                    "pool_node_id": str(tool_pool_id),  # type mismatch: tool != agent
                    "data": {"label": "Type Mismatch Agent", "system_prompt": "Keep local prompt"},
                },
                {
                    "id": "agent_3",
                    "type": "agent",
                    "position": {"x": 480, "y": 140},
                    "pool_node_id": str(hallucinated_pool_id),  # unknown UUID
                    "data": {"label": "Unknown Pool Agent", "system_prompt": "Keep other local"},
                },
                {"id": "e", "type": "end", "position": {"x": 720, "y": 0}, "data": {"label": "End"}},
            ],
            "edges": [
                {"id": "e1", "source": "s", "target": "sup_1"},
                {"id": "e2", "source": "sup_1", "target": "agent_1"},
                {"id": "e3", "source": "sup_1", "target": "agent_2"},
                {"id": "e4", "source": "sup_1", "target": "agent_3"},
                {"id": "e5", "source": "agent_1", "target": "e"},
                {"id": "e6", "source": "agent_2", "target": "e"},
                {"id": "e7", "source": "agent_3", "target": "e"},
            ],
        },
    }

    result = await generate_workflow_from_prompt(
        "Orchestrate billing and support",
        llm_client=RecordingFakeLLM([json.dumps(generated_payload)]),
        catalog_pool_nodes=[
            _pool_match(sup_pool_id, "Triage Lead", "supervisor"),
            _pool_match(agent_pool_id, "Billing Specialist", "agent"),
            _pool_match(tool_pool_id, "CRM Lookup Tool", "tool"),
        ],
        pool_nodes_by_id=pool_nodes_by_id,  # type: ignore[arg-type]
    )

    assert result.action == "generate_workflow"
    assert result.workflow is not None
    nodes_by_id = {n.id: n for n in result.workflow.nodes}

    sup_node = nodes_by_id["sup_1"]
    assert sup_node.pool_node_id == sup_pool_id
    assert sup_node.data.label == "Triage Lead"
    assert sup_node.data.provider == "openai"
    assert sup_node.data.model == "gpt-4o"
    assert sup_node.data.system_prompt == "Canonical supervisor prompt"
    assert sup_node.data.routing_strategy == "round_robin"
    assert sup_node.data.managed_agent_ids == ["agent_1", "agent_2", "agent_3"]

    agent1_node = nodes_by_id["agent_1"]
    assert agent1_node.pool_node_id == agent_pool_id
    assert agent1_node.data.label == "Billing Specialist"
    assert agent1_node.data.provider == "anthropic"
    assert agent1_node.data.rag_enabled is True
    assert agent1_node.data.rag_top_k == 7
    assert agent1_node.data.system_prompt == "Canonical billing prompt"

    agent2_node = nodes_by_id["agent_2"]
    assert agent2_node.pool_node_id is None
    assert agent2_node.data.system_prompt == "Keep local prompt"

    agent3_node = nodes_by_id["agent_3"]
    assert agent3_node.pool_node_id is None
    assert agent3_node.data.system_prompt == "Keep other local"

    assert result.reused_pool_nodes == [
        ReusedPoolNodeInfo(
            pool_node_id=sup_pool_id,
            canvas_node_id="sup_1",
            name="Triage Lead",
            node_type="supervisor",
        ),
        ReusedPoolNodeInfo(
            pool_node_id=agent_pool_id,
            canvas_node_id="agent_1",
            name="Billing Specialist",
            node_type="agent",
        ),
    ]


@pytest.mark.asyncio
async def test_copilot_endpoint_syncs_catalog_excludes_current_workflow_and_hydrates_pool_nodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    other_ctx = _make_ctx()
    current_wf_id = uuid4()
    pool_id = uuid4()
    foreign_pool_id = uuid4()

    own_pool_node = NodePool(
        id=pool_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        node_type="agent",
        name="Security Reviewer",
        description="Checks OWASP rules",
        config={
            "label": "Security Reviewer",
            "provider": "openai",
            "model": "gpt-4o",
            "system_prompt": "Canonical OWASP reviewer",
            "rag_enabled": True,
            "rag_top_k": 4,
        },
        tags=["security"],
        version=1,
    )
    foreign_pool_node = NodePool(
        id=foreign_pool_id,
        tenant_id=other_ctx.tenant_id,
        workspace_id=other_ctx.workspace_id,
        node_type="agent",
        name="Foreign Agent",
        description=None,
        config={"label": "Foreign Agent", "system_prompt": "Should never leak"},
        tags=[],
        version=1,
    )
    fake_db = FakePoolOnlySession([own_pool_node, foreign_pool_node])

    sync_calls: list[tuple[Any, TenantContext]] = []
    search_calls: list[dict[str, Any]] = []

    async def fake_ensure_catalog_synced(db: Any, call_ctx: TenantContext, **_: Any) -> int:
        sync_calls.append((db, call_ctx))
        return 1

    async def fake_search_catalog(
        db: Any,
        call_ctx: TenantContext,
        query: str,
        *,
        exclude_workflow_id: UUID | None = None,
        **_: Any,
    ) -> CatalogSearchResult:
        search_calls.append(
            {
                "db": db,
                "ctx": call_ctx,
                "query": query,
                "exclude_workflow_id": exclude_workflow_id,
            }
        )
        return CatalogSearchResult(
            workflows=[],
            pool_nodes=[
                _pool_match(pool_id, "Security Reviewer", "agent"),
                _pool_match(foreign_pool_id, "Foreign Agent", "agent"),
            ],
        )

    fake_llm = RecordingFakeLLM(
        [
            json.dumps(
                {
                    "action": "generate_workflow",
                    "explanation": "Created security review workflow.",
                    "workflow": {
                        "schema_version": "1.0",
                        "execution_config": {"recursion_limit": 25, "timeout_seconds": 300},
                        "nodes": [
                            {"id": "s", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
                            {
                                "id": "sec",
                                "type": "agent",
                                "position": {"x": 240, "y": 0},
                                "pool_node_id": str(pool_id),
                                "data": {"label": "Draft Sec", "system_prompt": "Draft"},
                            },
                            {
                                "id": "for",
                                "type": "agent",
                                "position": {"x": 240, "y": 140},
                                "pool_node_id": str(foreign_pool_id),
                                "data": {"label": "Local Only", "system_prompt": "Local"},
                            },
                            {"id": "e", "type": "end", "position": {"x": 480, "y": 0}, "data": {"label": "End"}},
                        ],
                        "edges": [
                            {"id": "e1", "source": "s", "target": "sec"},
                            {"id": "e2", "source": "s", "target": "for"},
                            {"id": "e3", "source": "sec", "target": "e"},
                            {"id": "e4", "source": "for", "target": "e"},
                        ],
                    },
                }
            )
        ]
    )

    monkeypatch.setattr(copilot_api, "ensure_catalog_synced", fake_ensure_catalog_synced)
    monkeypatch.setattr(copilot_api, "search_catalog", fake_search_catalog)
    monkeypatch.setattr("app.engine.copilot.LiteLLMClient", lambda: fake_llm)

    fastapi_app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    fastapi_app.dependency_overrides[get_tenant_db] = lambda: fake_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/v1/copilot/generate",
                json={
                    "prompt": "Build an OWASP security review pipeline",
                    "current_workflow_id": str(current_wf_id),
                    "force_new": True,
                },
            )
    finally:
        fastapi_app.dependency_overrides.clear()

    assert resp.status_code == 200
    body = resp.json()
    assert len(sync_calls) == 1
    assert sync_calls[0][1] == ctx
    assert len(search_calls) == 1
    assert search_calls[0]["exclude_workflow_id"] == current_wf_id
    assert body["action"] == "generate_workflow"
    assert body["reused_workflow"] is None
    assert body["reused_pool_nodes"] == [
        {
            "pool_node_id": str(pool_id),
            "canvas_node_id": "sec",
            "name": "Security Reviewer",
            "node_type": "agent",
        }
    ]
    nodes_by_id = {n["id"]: n for n in body["workflow"]["nodes"]}
    assert nodes_by_id["sec"]["data"]["system_prompt"] == "Canonical OWASP reviewer"
    assert nodes_by_id["for"]["pool_node_id"] is None
    assert nodes_by_id["for"]["data"]["system_prompt"] == "Local"


@pytest.mark.asyncio
async def test_copilot_endpoint_returns_reuse_workflow_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    wf_id = uuid4()
    fake_db = FakePoolOnlySession([])

    async def fake_ensure_catalog_synced(*_: Any, **__: Any) -> int:
        return 0

    async def fake_search_catalog(*_: Any, **__: Any) -> CatalogSearchResult:
        return CatalogSearchResult(
            workflows=[_workflow_match(wf_id, "Incident Responder", "Handles P1 incidents")],
            pool_nodes=[],
        )

    fake_llm = RecordingFakeLLM(
        [
            json.dumps(
                {
                    "action": "reuse_workflow",
                    "reused_workflow_id": str(wf_id),
                    "explanation": "Incident Responder already handles P1 alerts.",
                }
            )
        ]
    )

    monkeypatch.setattr(copilot_api, "ensure_catalog_synced", fake_ensure_catalog_synced)
    monkeypatch.setattr(copilot_api, "search_catalog", fake_search_catalog)
    monkeypatch.setattr("app.engine.copilot.LiteLLMClient", lambda: fake_llm)

    fastapi_app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    fastapi_app.dependency_overrides[get_tenant_db] = lambda: fake_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/v1/copilot/generate",
                json={"prompt": "Handle P1 production incidents"},
            )
    finally:
        fastapi_app.dependency_overrides.clear()

    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "reuse_workflow"
    assert body["workflow"] is None
    assert body["reused_workflow"] == {
        "id": str(wf_id),
        "name": "Incident Responder",
        "description": "Handles P1 incidents",
    }
    assert body["reused_pool_nodes"] == []


@pytest.mark.asyncio
async def test_copilot_generate_dev_returns_updated_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_llm = RecordingFakeLLM(
        [
            json.dumps(
                {
                    "action": "generate_workflow",
                    "explanation": "Dev generated workflow",
                    "workflow": _minimal_workflow_dict(),
                }
            )
        ]
    )
    monkeypatch.setattr(
        copilot_api,
        "get_settings",
        lambda: Settings(app_env="development", deepseek_api_key="dev-key"),
    )
    monkeypatch.setattr("app.engine.copilot.LiteLLMClient", lambda: fake_llm)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test"
    ) as client:
        resp = await client.post(
            "/api/v1/copilot/generate-dev",
            json={"prompt": "Create a simple workflow"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "generate_workflow"
    assert body["reused_workflow"] is None
    assert body["reused_pool_nodes"] == []
    assert len(body["workflow"]["nodes"]) == 2
