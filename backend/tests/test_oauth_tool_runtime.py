"""TDD tests for OAuth2 token resolver wiring in tool_runtime, executions, and Celery worker."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from app.api.v1 import executions as executions_api
from app.core.crypto import encrypt_secret
from app.core.tenant import TenantContext
from app.engine.mcp_client import DynamicToolSpec
from app.engine.tool_runtime import build_agent_tool_provider, build_tool_executor
from app.schemas.workflow import AgentHttpToolSpec, AgentOpenApiToolBinding, ToolNode
from app.workers import tasks as worker_tasks


def _make_ctx() -> TenantContext:
    return TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )


def _empty_state() -> dict:
    return {
        "input": {},
        "context": {},
        "last_output": "",
        "artifacts": [],
        "attachments": [],
    }


@pytest.mark.asyncio
async def test_tool_node_http_injects_oauth_bearer_and_redacts_non_2xx() -> None:
    tenant_id, workspace_id, conn_id = uuid4(), uuid4(), uuid4()
    oauth_token = "ya29.super-secret-oauth-token-123"
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(
            status_code=401,
            json={"error": f"bad token Bearer {oauth_token}", "raw": oauth_token},
            headers={"content-type": "application/json"},
        )

    transport = httpx.MockTransport(handler)
    resolver = AsyncMock(return_value=oauth_token)

    async with httpx.AsyncClient(transport=transport) as client:
        executor = build_tool_executor(
            None,
            tenant_id,
            workspace_id,
            http_client=client,
            oauth_token_resolver=resolver,
        )
        node = ToolNode(
            id="t-http-oauth",
            position={"x": 0, "y": 0},
            data={
                "label": "Call API",
                "tool_kind": "http",
                "oauth_connection_id": conn_id,
                "auth_scheme": "none",  # explicit oauth_connection_id still injects Bearer
                "static_params": {
                    "url": "https://api.example.com/v1/items",
                    "method": "GET",
                    "headers": {"Authorization": "Bearer stale-header"},
                },
            },
        )
        res = await executor(node, _empty_state())

    resolver.assert_awaited_once_with(conn_id)
    assert seen_headers[0]["authorization"] == f"Bearer {oauth_token}"
    assert res["ok"] is False
    assert res["status_code"] == 401
    assert oauth_token not in json.dumps(res)


@pytest.mark.asyncio
async def test_tool_node_http_redacts_oauth_token_on_exception() -> None:
    tenant_id, workspace_id, conn_id = uuid4(), uuid4(), uuid4()
    oauth_token = "tok-exc-secret-999"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed with Bearer {oauth_token}", request=request)

    resolver = AsyncMock(return_value=oauth_token)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(
            None,
            tenant_id,
            workspace_id,
            http_client=client,
            oauth_token_resolver=resolver,
        )
        node = ToolNode(
            id="t-http-err",
            position={"x": 0, "y": 0},
            data={
                "label": "Call API",
                "tool_kind": "http",
                "oauth_connection_id": conn_id,
                "static_params": {"url": "https://api.example.com/v1/fail", "method": "GET"},
            },
        )
        with pytest.raises(RuntimeError) as exc_info:
            await executor(node, _empty_state())

    assert oauth_token not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


@pytest.mark.asyncio
async def test_tool_node_http_raises_when_oauth_resolver_missing() -> None:
    tenant_id, workspace_id, conn_id = uuid4(), uuid4(), uuid4()
    executor = build_tool_executor(None, tenant_id, workspace_id)
    node = ToolNode(
        id="t-http-no-res",
        position={"x": 0, "y": 0},
        data={
            "label": "Call API",
            "tool_kind": "http",
            "oauth_connection_id": conn_id,
            "static_params": {"url": "https://api.example.com/v1/items", "method": "GET"},
        },
    )

    with pytest.raises(ValueError, match="oauth_token_resolver"):
        await executor(node, _empty_state())


@pytest.mark.asyncio
async def test_tool_node_openapi_injects_oauth_bearer_and_redacts_error() -> None:
    tenant_id, workspace_id, conn_id = uuid4(), uuid4(), uuid4()
    oauth_token = "openapi-oauth-secret-456"
    seen_auth: list[str] = []

    fake_spec = {
        "openapi": "3.0.0",
        "info": {"title": "CRM", "version": "1.0.0"},
        "servers": [{"url": "https://crm.example.com"}],
        "paths": {
            "/leads": {
                "get": {
                    "operationId": "listLeads",
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization", ""))
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=fake_spec)
        return httpx.Response(
            403,
            json={"detail": f"denied token {oauth_token}"},
            headers={"content-type": "application/json"},
        )

    resolver = AsyncMock(return_value=oauth_token)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(
            None,
            tenant_id,
            workspace_id,
            http_client=client,
            oauth_token_resolver=resolver,
        )
        node = ToolNode(
            id="t-openapi-oauth",
            position={"x": 0, "y": 0},
            data={
                "label": "List Leads",
                "tool_kind": "openapi",
                "openapi_spec_url": "https://crm.example.com/openapi.json",
                "operation_name": "listLeads",
                "oauth_connection_id": conn_id,
            },
        )
        res = await executor(node, _empty_state())

    resolver.assert_awaited_once_with(conn_id)
    assert seen_auth == [f"Bearer {oauth_token}", f"Bearer {oauth_token}"]
    assert res["ok"] is False
    assert oauth_token not in json.dumps(res)


@pytest.mark.asyncio
async def test_tool_node_mcp_merges_static_headers_and_oauth_token_and_redacts() -> None:
    tenant_id, workspace_id, server_id, conn_id = uuid4(), uuid4(), uuid4(), uuid4()
    oauth_token = "mcp-oauth-secret-789"
    enc_headers = encrypt_secret(
        json.dumps({"X-Custom": "abc", "authorization": "Bearer old-static"}),
        aad=str(tenant_id),
    )
    fake_server = SimpleNamespace(
        id=server_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        transport="sse",
        endpoint_or_command="https://mcp.example.com/sse",
        encrypted_auth_headers=enc_headers,
        oauth_connection_id=conn_id,
        is_active=True,
    )
    captured: dict[str, object] = {}

    class FakeMCPClient:
        def __init__(self, *, transport, endpoint_or_command, auth_headers=None, http_client=None):
            captured["auth_headers"] = auth_headers

        async def call_tool(self, name, args):
            raise RuntimeError(f"MCP error leaking Bearer {oauth_token}")

    resolver = AsyncMock(return_value=oauth_token)
    mock_db = AsyncMock()
    executor = build_tool_executor(
        mock_db,
        tenant_id,
        workspace_id,
        oauth_token_resolver=resolver,
    )
    node = ToolNode(
        id="t-mcp-oauth",
        position={"x": 0, "y": 0},
        data={
            "label": "Run MCP",
            "tool_kind": "mcp",
            "mcp_server_id": server_id,
            "operation_name": "sync_contacts",
        },
    )

    with (
        patch(
            "app.engine.tool_runtime._load_active_mcp_server",
            new=AsyncMock(return_value=fake_server),
        ),
        patch("app.engine.tool_runtime.MCPClient", FakeMCPClient),
    ):
        with pytest.raises(RuntimeError) as exc_info:
            await executor(node, _empty_state())

    resolver.assert_awaited_once_with(conn_id)
    assert captured["auth_headers"] == {
        "X-Custom": "abc",
        "Authorization": f"Bearer {oauth_token}",
    }
    assert oauth_token not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


@pytest.mark.asyncio
async def test_agent_tool_provider_disambiguates_and_resolves_oauth_for_all_sources() -> None:
    tenant_id, workspace_id = uuid4(), uuid4()
    conn_a, conn_b, conn_mcp, server_id = uuid4(), uuid4(), uuid4(), uuid4()
    tokens = {
        conn_a: "tok-conn-alpha",
        conn_b: "tok-conn-beta",
        conn_mcp: "tok-conn-mcp",
    }
    seen_calls: list[tuple[str, str]] = []

    fake_spec = {
        "openapi": "3.0.0",
        "info": {"title": "Svc", "version": "1.0.0"},
        "servers": [{"url": "https://svc.example.com"}],
        "paths": {
            "/me": {
                "get": {
                    "operationId": "getMe",
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen_calls.append((str(request.url), request.headers.get("authorization", "")))
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=fake_spec)
        return httpx.Response(200, json={"ok": True, "auth_seen": True})

    async def resolver(cid):
        return tokens[cid]

    fake_server = SimpleNamespace(
        id=server_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        transport="sse",
        endpoint_or_command="https://mcp.example.com/sse",
        encrypted_auth_headers=encrypt_secret(json.dumps({"X-Tenant": "t1"}), aad=str(tenant_id)),
        oauth_connection_id=conn_mcp,
        is_active=True,
    )
    captured_mcp_headers: list[dict[str, str] | None] = []

    class FakeMCPClient:
        def __init__(self, *, transport, endpoint_or_command, auth_headers=None, http_client=None):
            captured_mcp_headers.append(auth_headers)

        async def list_tools(self):
            return [
                DynamicToolSpec(
                    name="mcp_ping",
                    description="Ping",
                    parameters_schema={"type": "object", "properties": {}},
                    source_kind="mcp",
                    metadata={},
                )
            ]

        async def call_tool(self, name, args):
            return {"ok": True, "output": "pong"}

    mock_db = AsyncMock()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = build_agent_tool_provider(
            mock_db,
            tenant_id,
            workspace_id,
            http_client=client,
            oauth_token_resolver=resolver,
        )
        with (
            patch(
                "app.engine.tool_runtime._load_active_mcp_server",
                new=AsyncMock(return_value=fake_server),
            ),
            patch("app.engine.tool_runtime.MCPClient", FakeMCPClient),
        ):
            specs = await provider.list_agent_tools(
                mcp_server_ids=[server_id],
                openapi_tools=[
                    AgentOpenApiToolBinding(
                        spec_url="https://svc.example.com/openapi.json",
                        oauth_connection_id=conn_a,
                    ),
                    AgentOpenApiToolBinding(
                        spec_url="https://svc.example.com/openapi.json",
                        oauth_connection_id=conn_b,
                    ),
                ],
                http_tools=[
                    AgentHttpToolSpec(
                        name="fetch_profile",
                        description="Profile A",
                        url="https://svc.example.com/profile",
                        method="GET",
                        oauth_connection_id=conn_a,
                    ),
                    AgentHttpToolSpec(
                        name="fetch_profile",
                        description="Profile B",
                        url="https://svc.example.com/profile",
                        method="GET",
                        oauth_connection_id=conn_b,
                    ),
                ],
            )

            names = [s.name for s in specs]
            assert names == [
                "mcp_ping",
                "getMe",
                "getMe__2",
                "fetch_profile",
                "fetch_profile__2",
            ]

            await provider.call_tool("mcp_ping", {})
            await provider.call_tool("getMe", {})
            await provider.call_tool("getMe__2", {})
            await provider.call_tool("fetch_profile", {})
            await provider.call_tool("fetch_profile__2", {})

    assert captured_mcp_headers == [
        {"X-Tenant": "t1", "Authorization": f"Bearer {tokens[conn_mcp]}"},
        {"X-Tenant": "t1", "Authorization": f"Bearer {tokens[conn_mcp]}"},
    ]
    assert seen_calls == [
        ("https://svc.example.com/openapi.json", f"Bearer {tokens[conn_a]}"),
        ("https://svc.example.com/openapi.json", f"Bearer {tokens[conn_b]}"),
        ("https://svc.example.com/me", f"Bearer {tokens[conn_a]}"),
        ("https://svc.example.com/me", f"Bearer {tokens[conn_b]}"),
        ("https://svc.example.com/profile", f"Bearer {tokens[conn_a]}"),
        ("https://svc.example.com/profile", f"Bearer {tokens[conn_b]}"),
    ]


@pytest.mark.asyncio
async def test_agent_tool_provider_raises_when_oauth_resolver_missing() -> None:
    tenant_id, workspace_id, conn_id = uuid4(), uuid4(), uuid4()
    provider = build_agent_tool_provider(AsyncMock(), tenant_id, workspace_id)
    await provider.list_agent_tools(
        mcp_server_ids=[],
        http_tools=[
            AgentHttpToolSpec(
                name="fetch_profile",
                description="Profile",
                url="https://svc.example.com/profile",
                method="GET",
                oauth_connection_id=conn_id,
            )
        ],
    )
    with pytest.raises(ValueError, match="oauth_token_resolver"):
        await provider.call_tool("fetch_profile", {})


@pytest.mark.asyncio
async def test_executions_build_runtime_wires_oauth_token_resolver() -> None:
    ctx = _make_ctx()
    mock_db = AsyncMock()
    conn_id = uuid4()

    with (
        patch.object(executions_api, "build_tool_executor", wraps=executions_api.build_tool_executor) as spy_tool,
        patch.object(
            executions_api,
            "build_agent_tool_provider",
            wraps=executions_api.build_agent_tool_provider,
        ) as spy_agent,
        patch.object(
            executions_api,
            "resolve_valid_oauth_access_token",
            new=AsyncMock(return_value="resolved-oauth-token"),
        ) as mock_resolve,
    ):
        executions_api._build_runtime(mock_db, ctx)

        tool_resolver = spy_tool.call_args.kwargs.get("oauth_token_resolver")
        agent_resolver = spy_agent.call_args.kwargs.get("oauth_token_resolver")
        assert tool_resolver is not None
        assert agent_resolver is not None

        tok = await tool_resolver(conn_id)
        assert tok == "resolved-oauth-token"
        mock_resolve.assert_awaited_once_with(mock_db, ctx.tenant_id, ctx.workspace_id, conn_id)


@pytest.mark.asyncio
async def test_worker_execute_workflow_bg_wires_oauth_token_resolver() -> None:
    tenant_id, workspace_id, workflow_id, run_id, conn_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    fake_workflow = SimpleNamespace(
        id=workflow_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        definition={"schema_version": "1.0", "name": "BG OAuth", "nodes": [], "edges": []},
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
        patch.object(worker_tasks, "compile_workflow", return_value=fake_compiled),
        patch.object(worker_tasks, "build_tool_executor", wraps=worker_tasks.build_tool_executor) as spy_tool,
        patch.object(
            worker_tasks,
            "build_agent_tool_provider",
            wraps=worker_tasks.build_agent_tool_provider,
        ) as spy_agent,
        patch.object(
            worker_tasks,
            "resolve_valid_oauth_access_token",
            new=AsyncMock(return_value="worker-oauth-token"),
        ) as mock_resolve,
    ):
        await worker_tasks._execute_workflow_bg(
            run_id=run_id,
            workflow_id=workflow_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            input_payload={"prompt": "hi"},
        )

        tool_resolver = spy_tool.call_args.kwargs.get("oauth_token_resolver")
        agent_resolver = spy_agent.call_args.kwargs.get("oauth_token_resolver")
        assert tool_resolver is not None
        assert agent_resolver is not None

        tok = await tool_resolver(conn_id)
        assert tok == "worker-oauth-token"
        mock_resolve.assert_awaited_once_with(mock_db, tenant_id, workspace_id, conn_id)
