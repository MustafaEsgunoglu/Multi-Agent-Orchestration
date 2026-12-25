"""Tests for wiring tool_executor and agent_tool_provider across executions, worker, and MCP API."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1 import executions as executions_api
from app.api.v1 import mcp as mcp_api
from app.core.crypto import encrypt_secret
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.rls import get_tenant_db
from app.engine.mcp_client import DynamicToolSpec
from app.main import app
from app.workers import tasks as worker_tasks


def _make_ctx() -> TenantContext:
    return TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )


def test_build_runtime_wires_rag_tool_and_agent_provider() -> None:
    ctx = _make_ctx()
    mock_db = AsyncMock()

    runtime = executions_api._build_runtime(mock_db, ctx)

    assert runtime.tenant_id == ctx.tenant_id
    assert runtime.workspace_id == ctx.workspace_id
    assert runtime.api_key_resolver is not None
    assert runtime.rag_retriever is not None
    assert runtime.tool_executor is not None
    assert runtime.agent_tool_provider is not None


@pytest.mark.asyncio
async def test_stream_workflow_dev_binds_tool_executor_for_http_tool() -> None:
    definition = {
        "schema_version": "1.0",
        "nodes": [
            {
                "id": "start-1",
                "type": "start",
                "position": {"x": 0, "y": 0},
                "data": {"label": "Start"},
            },
            {
                "id": "tool-1",
                "type": "tool",
                "position": {"x": 200, "y": 0},
                "data": {
                    "label": "Fetch Status",
                    "tool_kind": "http",
                    "static_params": {
                        "url": "https://example.com/status",
                        "method": "GET",
                    },
                },
            },
            {
                "id": "end-1",
                "type": "end",
                "position": {"x": 400, "y": 0},
                "data": {"label": "End"},
            },
        ],
        "edges": [
            {"id": "e1", "source": "start-1", "target": "tool-1"},
            {"id": "e2", "source": "tool-1", "target": "end-1"},
        ],
    }

    fake_response = httpx.Response(
        status_code=200,
        json={"ok": True, "service": "status-api"},
        headers={"content-type": "application/json"},
    )

    class FakeOutboundClient:
        def __init__(self, *args, **kwargs):
            pass

        async def request(self, *args, **kwargs):
            return fake_response

        async def aclose(self):
            return None

    with (
        patch("app.api.v1.executions.get_settings") as mock_settings,
        patch("app.engine.tool_runtime.httpx.AsyncClient", FakeOutboundClient),
    ):
        mock_settings.return_value = SimpleNamespace(app_env="development")
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/v1/workflows/stream-dev",
                json={"definition": definition, "input": {"prompt": "ping"}},
            )

    assert resp.status_code == 200
    body = resp.text
    assert "no_executor_bound" not in body
    assert "status-api" in body
    assert "run_completed" in body


@pytest.mark.asyncio
async def test_list_mcp_server_tools_returns_tools_without_leaking_headers() -> None:
    ctx = _make_ctx()
    server_id = uuid4()
    secret_token = "super-secret-mcp-token-xyz"
    encrypted_headers = encrypt_secret(
        json.dumps({"Authorization": f"Bearer {secret_token}"}),
        aad=str(ctx.tenant_id),
    )
    fake_server = SimpleNamespace(
        id=server_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        transport="sse",
        endpoint_or_command="https://mcp.example.com/sse",
        encrypted_auth_headers=encrypted_headers,
        oauth_connection_id=None,
        is_active=True,
    )
    fake_tools = [
        DynamicToolSpec(
            name="get_weather",
            description="Get weather for a city",
            parameters_schema={"type": "object", "properties": {"city": {"type": "string"}}},
            source_kind="mcp",
            metadata={"source": "mcp"},
        )
    ]

    mock_db = AsyncMock()
    captured_init: dict[str, object] = {}

    class FakeMCPClient:
        def __init__(self, *, transport, endpoint_or_command, auth_headers=None, http_client=None):
            captured_init["transport"] = transport
            captured_init["endpoint"] = endpoint_or_command
            captured_init["auth_headers"] = auth_headers

        async def list_tools(self):
            return fake_tools

    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: mock_db
    try:
        with (
            patch.object(
                mcp_api,
                "_load_active_mcp_server",
                new=AsyncMock(return_value=fake_server),
            ),
            patch.object(mcp_api, "MCPClient", FakeMCPClient),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get(f"/api/v1/integrations/mcp-servers/{server_id}/tools")
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    data = resp.json()
    assert data["server_id"] == str(server_id)
    assert data["tool_count"] == 1
    assert data["tools"][0]["name"] == "get_weather"
    assert secret_token not in resp.text
    assert captured_init["auth_headers"] == {"Authorization": f"Bearer {secret_token}"}


@pytest.mark.asyncio
async def test_list_mcp_server_tools_returns_404_when_missing_or_inactive() -> None:
    ctx = _make_ctx()
    server_id = uuid4()
    mock_db = AsyncMock()

    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: mock_db
    try:
        with patch.object(
            mcp_api,
            "_load_active_mcp_server",
            new=AsyncMock(side_effect=ValueError("Active MCP server not found.")),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get(f"/api/v1/integrations/mcp-servers/{server_id}/tools")
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_preview_openapi_tools_with_spec_url_uses_derived_base_url() -> None:
    ctx = _make_ctx()
    fake_spec = {
        "openapi": "3.0.0",
        "info": {"title": "Petstore", "version": "1.0.0"},
        "paths": {
            "/pets": {
                "get": {
                    "operationId": "listPets",
                    "summary": "List all pets",
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }

    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    try:
        with patch.object(
            mcp_api,
            "fetch_openapi_spec",
            new=AsyncMock(return_value=(fake_spec, "https://api.petstore.example/v1")),
        ) as mock_fetch:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.post(
                    "/api/v1/integrations/openapi/preview-tools",
                    json={"spec_url": "https://api.petstore.example/openapi.json"},
                )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    mock_fetch.assert_awaited_once_with("https://api.petstore.example/openapi.json")
    data = resp.json()
    assert data["tool_count"] == 1
    assert data["tools"][0]["name"] == "listPets"
    assert data["tools"][0]["metadata"]["base_url"] == "https://api.petstore.example/v1"


@pytest.mark.asyncio
async def test_preview_openapi_tools_requires_spec_or_spec_url() -> None:
    ctx = _make_ctx()
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post("/api/v1/integrations/openapi/preview-tools", json={})
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_preview_openapi_tools_requires_auth() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post(
            "/api/v1/integrations/openapi/preview-tools",
            json={"spec_url": "https://api.petstore.example/openapi.json"},
        )

    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_execute_workflow_bg_wires_rag_tool_and_agent_provider() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    workflow_id = uuid4()
    run_id = uuid4()

    fake_workflow = SimpleNamespace(
        id=workflow_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        definition={"schema_version": "1.0", "name": "BG Test", "nodes": [], "edges": []},
    )
    fake_run = SimpleNamespace(
        id=run_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        status="running",
        output_payload=None,
        total_tokens=0,
        estimated_cost_usd=0,
        completed_at=None,
    )

    mock_db = AsyncMock()
    mock_db.scalar = AsyncMock(side_effect=[fake_workflow, fake_run])
    mock_db.add = MagicMock()

    mock_begin_cm = AsyncMock()
    mock_begin_cm.__aenter__ = AsyncMock(return_value=None)
    mock_begin_cm.__aexit__ = AsyncMock(return_value=None)
    mock_db.begin = MagicMock(return_value=mock_begin_cm)

    mock_session_cm = AsyncMock()
    mock_session_cm.__aenter__ = AsyncMock(return_value=mock_db)
    mock_session_cm.__aexit__ = AsyncMock(return_value=None)

    mock_session_factory = MagicMock(return_value=mock_session_cm)

    captured_runtime = {}
    fake_compiled = MagicMock()
    fake_compiled.ainvoke = AsyncMock(
        return_value=SimpleNamespace(
            status="completed",
            output="done",
            total_tokens=0,
            total_cost_usd=0.0,
            step_metrics=[],
        )
    )

    def fake_compile(definition, runtime, checkpointer=None):
        captured_runtime["runtime"] = runtime
        return fake_compiled

    mock_engine = MagicMock()
    mock_engine.dispose = AsyncMock()

    with (
        patch.object(
            worker_tasks,
            "_create_worker_session_factory",
            return_value=(mock_engine, mock_session_factory),
        ),
        patch.object(
            worker_tasks,
            "resolve_workflow_pool_nodes",
            new=AsyncMock(side_effect=lambda _db, _ctx, defn: defn),
        ),
        patch.object(worker_tasks, "set_tenant_context", new=AsyncMock()),
        patch.object(worker_tasks, "compile_workflow", side_effect=fake_compile),
    ):
        result = await worker_tasks._execute_workflow_bg(
            run_id=run_id,
            workflow_id=workflow_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            input_payload={"prompt": "hello"},
        )

    assert result == {"run_id": str(run_id), "status": "completed"}
    rt = captured_runtime["runtime"]
    assert rt.rag_retriever is not None
    assert rt.tool_executor is not None
    assert rt.agent_tool_provider is not None
