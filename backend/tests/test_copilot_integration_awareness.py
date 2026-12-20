"""Tests for Copilot integration awareness (MCP, OpenAPI, HTTP, OAuth2) and ID sanitization."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.sql.selectable import Select

from app.api.v1 import copilot as copilot_api
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import McpServer, NodePool, OAuthConnection
from app.db.rls import get_tenant_db
from app.engine.copilot import (
    COPILOT_SYSTEM_PROMPT,
    AvailableMcpServer,
    AvailableOAuthConnection,
    generate_workflow_from_prompt,
)
from app.engine.llm import LLMCallResult
from app.main import app as fastapi_app
from app.rag.catalog import CatalogSearchResult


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
            prompt_tokens=100,
            completion_tokens=60,
            total_tokens=160,
            estimated_cost_usd=0.0004,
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


class FakeWorkspaceSession:
    """AsyncSession double supporting NodePool, McpServer, and OAuthConnection queries."""

    def __init__(
        self,
        *,
        pool_nodes: list[NodePool] | None = None,
        mcp_servers: list[McpServer] | None = None,
        oauth_connections: list[OAuthConnection] | None = None,
    ) -> None:
        self.pool_nodes = list(pool_nodes or [])
        self.mcp_servers = list(mcp_servers or [])
        self.oauth_connections = list(oauth_connections or [])
        self.executed_statements: list[Any] = []

    async def scalar(self, stmt: Any) -> Any | None:
        return (await self.execute(stmt)).scalar()

    async def execute(self, stmt: Any) -> _FakeExecResult:
        self.executed_statements.append(stmt)
        if not isinstance(stmt, Select):
            return _FakeExecResult([])

        entity = stmt.column_descriptions[0].get("entity")
        compiled = stmt.compile()
        params = compiled.params
        tenant_val = next((v for k, v in params.items() if "tenant_id" in k), None)
        workspace_val = next((v for k, v in params.items() if "workspace_id" in k), None)
        sql_text = str(compiled).lower()

        rows: list[Any]
        if entity is NodePool:
            rows = self.pool_nodes
        elif entity is McpServer:
            rows = self.mcp_servers
        elif entity is OAuthConnection:
            rows = self.oauth_connections
        else:
            return _FakeExecResult([])

        matched: list[Any] = []
        for row in rows:
            if tenant_val is not None and row.tenant_id != tenant_val:
                continue
            if workspace_val is not None and row.workspace_id != workspace_val:
                continue
            if entity is McpServer and "is_active is true" in sql_text and not row.is_active:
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


def _workflow_with_integrations(
    *,
    agent_mcp_ids: list[UUID],
    agent_openapi_oauth_id: UUID | None,
    agent_http_oauth_id: UUID | None,
    tool_mcp_id: UUID | None,
    tool_oauth_id: UUID | None,
) -> dict[str, Any]:
    return {
        "action": "generate_workflow",
        "explanation": "Created integration workflow.",
        "workflow": {
            "schema_version": "1.0",
            "execution_config": {"recursion_limit": 25, "timeout_seconds": 300},
            "nodes": [
                {
                    "id": "s",
                    "type": "start",
                    "position": {"x": 0, "y": 0},
                    "data": {"label": "Start"},
                },
                {
                    "id": "agent_1",
                    "type": "agent",
                    "position": {"x": 240, "y": 0},
                    "data": {
                        "label": "Integration Agent",
                        "mcp_server_ids": [str(i) for i in agent_mcp_ids],
                        "openapi_tools": [
                            {
                                "spec_url": "https://api.example.com/openapi.json",
                                "allowed_operations": ["listItems"],
                                "oauth_connection_id": (
                                    str(agent_openapi_oauth_id)
                                    if agent_openapi_oauth_id is not None
                                    else None
                                ),
                            }
                        ],
                        "http_tools": [
                            {
                                "name": "fetch_status",
                                "description": "Fetches status from external API",
                                "method": "GET",
                                "url": "https://api.example.com/status",
                                "oauth_connection_id": (
                                    str(agent_http_oauth_id)
                                    if agent_http_oauth_id is not None
                                    else None
                                ),
                            }
                        ],
                    },
                },
                {
                    "id": "tool_1",
                    "type": "tool",
                    "position": {"x": 480, "y": 0},
                    "data": {
                        "label": "MCP Action",
                        "tool_kind": "mcp",
                        "mcp_server_id": str(tool_mcp_id) if tool_mcp_id is not None else None,
                        "oauth_connection_id": (
                            str(tool_oauth_id) if tool_oauth_id is not None else None
                        ),
                        "static_params": {"query": "{{last_output}}"},
                    },
                },
                {
                    "id": "e",
                    "type": "end",
                    "position": {"x": 720, "y": 0},
                    "data": {"label": "End"},
                },
            ],
            "edges": [
                {"id": "e1", "source": "s", "target": "agent_1"},
                {"id": "e2", "source": "agent_1", "target": "tool_1"},
                {"id": "e3", "source": "tool_1", "target": "e"},
            ],
        },
    }


def test_system_prompt_documents_integration_fields_and_templates() -> None:
    assert "openapi_tools" in COPILOT_SYSTEM_PROMPT
    assert "http_tools" in COPILOT_SYSTEM_PROMPT
    assert "mcp_server_ids" in COPILOT_SYSTEM_PROMPT
    assert "oauth_connection_id" in COPILOT_SYSTEM_PROMPT
    assert "static_params" in COPILOT_SYSTEM_PROMPT
    assert "{{last_output}}" in COPILOT_SYSTEM_PROMPT
    assert "{{input.*}}" in COPILOT_SYSTEM_PROMPT
    assert "{{context.*}}" in COPILOT_SYSTEM_PROMPT
    assert "Available MCP Servers" in COPILOT_SYSTEM_PROMPT
    assert "Available OAuth2 Connections" in COPILOT_SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_generate_workflow_formats_integrations_without_secrets() -> None:
    mcp_id = uuid4()
    oauth_id = uuid4()
    payload = _workflow_with_integrations(
        agent_mcp_ids=[mcp_id],
        agent_openapi_oauth_id=oauth_id,
        agent_http_oauth_id=oauth_id,
        tool_mcp_id=mcp_id,
        tool_oauth_id=oauth_id,
    )
    llm = RecordingFakeLLM([json.dumps(payload)])

    await generate_workflow_from_prompt(
        "Use Slack MCP and GitHub OAuth2",
        llm_client=llm,
        available_mcp_servers=[
            AvailableMcpServer(id=mcp_id, name="Slack MCP", transport="sse", has_oauth=True)
        ],
        available_oauth_connections=[
            AvailableOAuthConnection(
                id=oauth_id,
                name="GitHub Workspace",
                provider="github",
                status="connected",
                scopes=("repo", "read:user"),
            )
        ],
    )

    user_msg = llm.calls[0][1]["content"]
    assert "Available MCP Servers:" in user_msg
    assert str(mcp_id) in user_msg
    assert "Slack MCP" in user_msg
    assert "sse" in user_msg
    assert "Available OAuth2 Connections:" in user_msg
    assert str(oauth_id) in user_msg
    assert "GitHub Workspace" in user_msg
    assert "github" in user_msg
    assert "connected" in user_msg
    assert "repo" in user_msg
    assert "read:user" in user_msg
    assert "encrypted_" not in user_msg
    assert "endpoint_or_command" not in user_msg


@pytest.mark.asyncio
async def test_generate_workflow_preserves_valid_and_strips_hallucinated_ids() -> None:
    valid_mcp = uuid4()
    fake_mcp = uuid4()
    valid_oauth = uuid4()
    fake_oauth = uuid4()

    payload = _workflow_with_integrations(
        agent_mcp_ids=[valid_mcp, fake_mcp],
        agent_openapi_oauth_id=valid_oauth,
        agent_http_oauth_id=fake_oauth,
        tool_mcp_id=fake_mcp,
        tool_oauth_id=fake_oauth,
    )
    llm = RecordingFakeLLM([json.dumps(payload)])

    result = await generate_workflow_from_prompt(
        "Run integration workflow",
        llm_client=llm,
        available_mcp_servers=[
            AvailableMcpServer(id=valid_mcp, name="Valid MCP", transport="sse", has_oauth=False)
        ],
        available_oauth_connections=[
            AvailableOAuthConnection(
                id=valid_oauth,
                name="Valid OAuth",
                provider="slack",
                status="connected",
                scopes=("chat:write",),
            )
        ],
    )

    assert result.workflow is not None
    nodes = {n.id: n for n in result.workflow.nodes}
    agent = nodes["agent_1"]
    tool = nodes["tool_1"]

    assert agent.data.mcp_server_ids == [valid_mcp]
    assert agent.data.openapi_tools[0].oauth_connection_id == valid_oauth
    assert agent.data.http_tools[0].oauth_connection_id is None
    assert tool.data.mcp_server_id is None
    assert tool.data.oauth_connection_id is None


@pytest.mark.asyncio
async def test_generate_workflow_empty_lists_strip_all_ids() -> None:
    fake_mcp = uuid4()
    fake_oauth = uuid4()
    payload = _workflow_with_integrations(
        agent_mcp_ids=[fake_mcp],
        agent_openapi_oauth_id=fake_oauth,
        agent_http_oauth_id=fake_oauth,
        tool_mcp_id=fake_mcp,
        tool_oauth_id=fake_oauth,
    )
    llm = RecordingFakeLLM([json.dumps(payload)])

    result = await generate_workflow_from_prompt(
        "Run integration workflow without any configured integrations",
        llm_client=llm,
        available_mcp_servers=[],
        available_oauth_connections=[],
    )

    assert result.workflow is not None
    nodes = {n.id: n for n in result.workflow.nodes}
    agent = nodes["agent_1"]
    tool = nodes["tool_1"]

    assert agent.data.mcp_server_ids == []
    assert agent.data.openapi_tools[0].oauth_connection_id is None
    assert agent.data.http_tools[0].oauth_connection_id is None
    assert tool.data.mcp_server_id is None
    assert tool.data.oauth_connection_id is None


@pytest.mark.asyncio
async def test_generate_workflow_none_lists_leave_ids_untouched() -> None:
    mcp_id = uuid4()
    oauth_id = uuid4()
    payload = _workflow_with_integrations(
        agent_mcp_ids=[mcp_id],
        agent_openapi_oauth_id=oauth_id,
        agent_http_oauth_id=oauth_id,
        tool_mcp_id=mcp_id,
        tool_oauth_id=oauth_id,
    )
    llm = RecordingFakeLLM([json.dumps(payload)])

    result = await generate_workflow_from_prompt(
        "Keep UUIDs untouched when context lists are omitted",
        llm_client=llm,
        available_mcp_servers=None,
        available_oauth_connections=None,
    )

    assert result.workflow is not None
    nodes = {n.id: n for n in result.workflow.nodes}
    agent = nodes["agent_1"]
    tool = nodes["tool_1"]

    assert agent.data.mcp_server_ids == [mcp_id]
    assert agent.data.openapi_tools[0].oauth_connection_id == oauth_id
    assert agent.data.http_tools[0].oauth_connection_id == oauth_id
    assert tool.data.mcp_server_id == mcp_id
    assert tool.data.oauth_connection_id == oauth_id


@pytest.mark.asyncio
async def test_copilot_endpoint_forwards_workspace_mcp_and_oauth_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    other_ctx = _make_ctx()

    own_mcp_id = uuid4()
    inactive_mcp_id = uuid4()
    foreign_mcp_id = uuid4()
    own_oauth_id = uuid4()
    foreign_oauth_id = uuid4()

    mcp_servers = [
        McpServer(
            id=own_mcp_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            name="Internal Jira MCP",
            transport="sse",
            endpoint_or_command="https://secret-internal.example.com/sse",
            encrypted_auth_headers="enc-header-secret",
            oauth_connection_id=own_oauth_id,
            is_active=True,
        ),
        McpServer(
            id=inactive_mcp_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            name="Disabled MCP",
            transport="stdio",
            endpoint_or_command="npx secret-cmd",
            is_active=False,
        ),
        McpServer(
            id=foreign_mcp_id,
            tenant_id=other_ctx.tenant_id,
            workspace_id=other_ctx.workspace_id,
            name="Foreign MCP",
            transport="sse",
            endpoint_or_command="https://foreign.example.com/sse",
            is_active=True,
        ),
    ]
    oauth_connections = [
        OAuthConnection(
            id=own_oauth_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            name="Jira OAuth",
            provider="custom",
            authorization_url="https://auth.example.com/authorize",
            token_url="https://auth.example.com/token",
            scopes=["read:jira", "write:jira"],
            encrypted_client_secret="enc-client-secret",
            encrypted_access_token="enc-access-token",
            encrypted_refresh_token="enc-refresh-token",
            status="connected",
        ),
        OAuthConnection(
            id=foreign_oauth_id,
            tenant_id=other_ctx.tenant_id,
            workspace_id=other_ctx.workspace_id,
            name="Foreign OAuth",
            provider="github",
            authorization_url="https://github.com/login/oauth/authorize",
            token_url="https://github.com/login/oauth/access_token",
            scopes=["repo"],
            status="connected",
        ),
    ]

    fake_db = FakeWorkspaceSession(
        mcp_servers=mcp_servers,
        oauth_connections=oauth_connections,
    )

    async def fake_ensure_catalog_synced(*_: Any, **__: Any) -> int:
        return 0

    async def fake_search_catalog(*_: Any, **__: Any) -> CatalogSearchResult:
        return CatalogSearchResult(workflows=[], pool_nodes=[])

    captured_kwargs: dict[str, Any] = {}

    async def fake_generate_workflow_from_prompt(*args: Any, **kwargs: Any) -> Any:
        captured_kwargs.update(kwargs)
        from app.engine.copilot import CopilotResult
        from app.schemas.workflow import WorkflowDefinition

        return CopilotResult(
            action="generate_workflow",
            workflow=WorkflowDefinition.model_validate(
                {
                    "schema_version": "1.0",
                    "execution_config": {"recursion_limit": 25, "timeout_seconds": 300},
                    "nodes": [
                        {
                            "id": "s",
                            "type": "start",
                            "position": {"x": 0, "y": 0},
                            "data": {"label": "Start"},
                        },
                        {
                            "id": "e",
                            "type": "end",
                            "position": {"x": 240, "y": 0},
                            "data": {"label": "End"},
                        },
                    ],
                    "edges": [{"id": "e1", "source": "s", "target": "e"}],
                }
            ),
            explanation="ok",
        )

    monkeypatch.setattr(copilot_api, "ensure_catalog_synced", fake_ensure_catalog_synced)
    monkeypatch.setattr(copilot_api, "search_catalog", fake_search_catalog)
    monkeypatch.setattr(
        copilot_api, "generate_workflow_from_prompt", fake_generate_workflow_from_prompt
    )

    fastapi_app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    fastapi_app.dependency_overrides[get_tenant_db] = lambda: fake_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/v1/copilot/generate",
                json={"prompt": "Create a Jira ticket triage workflow"},
            )
    finally:
        fastapi_app.dependency_overrides.clear()

    assert resp.status_code == 200
    assert captured_kwargs["available_mcp_servers"] == [
        AvailableMcpServer(
            id=own_mcp_id,
            name="Internal Jira MCP",
            transport="sse",
            has_oauth=True,
        )
    ]
    assert captured_kwargs["available_oauth_connections"] == [
        AvailableOAuthConnection(
            id=own_oauth_id,
            name="Jira OAuth",
            provider="custom",
            status="connected",
            scopes=("read:jira", "write:jira"),
        )
    ]
