"""Unit tests for the centralized multi-tenant tool runtime."""

from __future__ import annotations

import json
import os
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

os.environ.setdefault("MASTER_ENCRYPTION_KEY", "01" * 32)

from app.core.crypto import encrypt_secret
from app.db.models import McpServer
from app.engine.tool_runtime import (
    DefaultAgentToolProvider,
    build_agent_tool_provider,
    build_tool_executor,
    resolve_template_params,
)
from app.rag.retriever import RetrievedChunk
from app.schemas.workflow import NodePosition, ToolNode, ToolNodeData


class _FakeResult:
    def __init__(self, row: Any) -> None:
        self._row = row

    def scalar_one_or_none(self) -> Any:
        return self._row


class _FakeAsyncSession:
    """Minimal AsyncSession double filtering McpServer records by tenant/workspace/active."""

    def __init__(self, servers: list[McpServer]) -> None:
        self._servers = servers
        self.executed_statements: list[Any] = []

    async def execute(self, statement: Any) -> _FakeResult:
        self.executed_statements.append(statement)
        compiled = statement.compile()
        sql_text = str(compiled).lower()
        assert "tenant_id" in sql_text
        assert "workspace_id" in sql_text
        assert "is_active" in sql_text
        params = compiled.params
        for server in self._servers:
            if (
                server.id in params.values()
                and server.tenant_id in params.values()
                and server.workspace_id in params.values()
                and server.is_active is True
            ):
                return _FakeResult(server)
        return _FakeResult(None)


def _make_mcp_server(
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    endpoint: str = "https://mcp.example.com/rpc",
    auth_headers: dict[str, str] | None = None,
    is_active: bool = True,
    server_id: UUID | None = None,
) -> McpServer:
    encrypted = (
        encrypt_secret(json.dumps(auth_headers), aad=str(tenant_id))
        if auth_headers is not None
        else None
    )
    return McpServer(
        id=server_id or uuid4(),
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        name="Test MCP",
        transport="sse",
        endpoint_or_command=endpoint,
        encrypted_auth_headers=encrypted,
        is_active=is_active,
    )


def _make_tool_node(data: ToolNodeData, node_id: str = "tool_1") -> ToolNode:
    return ToolNode(
        id=node_id,
        position=NodePosition(x=0, y=0),
        data=data,
    )


def test_resolve_template_params_nested_and_unknown_placeholders() -> None:
    state: dict[str, Any] = {
        "last_output": "summary-42",
        "input": {"ticket_id": "TCK-100"},
        "context": {"user": "alice"},
    }
    params: dict[str, Any] = {
        "text": "Result={{last_output}}",
        "ticket": "{{ input.ticket_id }}",
        "nested": {
            "owner": "{{context.user}}",
            "missing_input": "{{input.missing}}",
            "missing_ctx": "{{context.nope}}",
            "unknown": "{{other.token}}",
            "count": 3,
            "ratio": 0.5,
            "enabled": True,
            "empty": None,
        },
        "items": ["{{last_output}}", {"by": "{{context.user}}"}, 7],
    }

    resolved = resolve_template_params(params, state)  # type: ignore[arg-type]

    assert resolved == {
        "text": "Result=summary-42",
        "ticket": "TCK-100",
        "nested": {
            "owner": "alice",
            "missing_input": "",
            "missing_ctx": "",
            "unknown": "{{other.token}}",
            "count": 3,
            "ratio": 0.5,
            "enabled": True,
            "empty": None,
        },
        "items": ["summary-42", {"by": "alice"}, 7],
    }


@pytest.mark.asyncio
async def test_tool_executor_mcp_decrypts_headers_and_does_not_leak_secret() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    secret_token = "super-secret-bearer-token-xyz"
    server = _make_mcp_server(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        auth_headers={"Authorization": f"Bearer {secret_token}"},
    )
    db = _FakeAsyncSession([server])
    captured_requests: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["method"] == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "serverInfo": {"name": "mock-mcp", "version": "1.0"},
                    },
                },
            )
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        captured_requests.append(
            (str(request.url), request.headers.get("authorization", ""), body)
        )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"content": [{"type": "text", "text": "ticket updated"}]},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(db, tenant_id, workspace_id, http_client=client)  # type: ignore[arg-type]
        node = _make_tool_node(
            ToolNodeData(
                label="Update Ticket",
                tool_kind="mcp",
                mcp_server_id=server.id,
                operation_name="update_ticket",
                static_params={"ticket_id": "{{input.ticket_id}}", "note": "{{last_output}}"},
            )
        )
        result = await executor(
            node,
            {"input": {"ticket_id": "TCK-9"}, "last_output": "fixed", "context": {}},
        )

    assert len(captured_requests) == 1
    _, auth_header, rpc_body = captured_requests[0]
    assert auth_header == f"Bearer {secret_token}"
    assert rpc_body["method"] == "tools/call"
    assert rpc_body["params"] == {
        "name": "update_ticket",
        "arguments": {"ticket_id": "TCK-9", "note": "fixed"},
    }
    assert result["tool_kind"] == "mcp"
    assert result["server_id"] == str(server.id)
    assert result["operation"] == "update_ticket"
    assert result["output"] == {"content": [{"type": "text", "text": "ticket updated"}]}
    assert secret_token not in json.dumps(result)


@pytest.mark.asyncio
async def test_tool_executor_mcp_rejects_missing_cross_tenant_or_inactive_server() -> None:
    tenant_id = uuid4()
    other_tenant_id = uuid4()
    workspace_id = uuid4()

    cross_tenant = _make_mcp_server(tenant_id=other_tenant_id, workspace_id=workspace_id)
    inactive = _make_mcp_server(tenant_id=tenant_id, workspace_id=workspace_id, is_active=False)
    missing_id = uuid4()

    db = _FakeAsyncSession([cross_tenant, inactive])
    executor = build_tool_executor(db, tenant_id, workspace_id)  # type: ignore[arg-type]

    for bad_id in (missing_id, cross_tenant.id, inactive.id):
        node = _make_tool_node(
            ToolNodeData(
                label="Bad MCP",
                tool_kind="mcp",
                mcp_server_id=bad_id,
                operation_name="ping",
            )
        )
        with pytest.raises(ValueError, match="not found in workspace"):
            await executor(node, {"input": {}, "last_output": "", "context": {}})


@pytest.mark.asyncio
async def test_tool_executor_openapi_caches_spec_and_invokes_operation() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    spec_fetch_count = 0
    invoked_paths: list[str] = []

    spec_doc = {
        "openapi": "3.0.0",
        "servers": [{"url": "https://api.example.com/v1"}],
        "paths": {
            "/users/{user_id}": {
                "get": {
                    "operationId": "get_user",
                    "summary": "Get user",
                    "parameters": [
                        {
                            "name": "user_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string"},
                        }
                    ],
                }
            }
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal spec_fetch_count
        if request.url.path == "/openapi.json":
            spec_fetch_count += 1
            return httpx.Response(200, json=spec_doc)
        invoked_paths.append(str(request.url))
        return httpx.Response(200, json={"user": request.url.path.split("/")[-1]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(None, tenant_id, workspace_id, http_client=client)
        node = _make_tool_node(
            ToolNodeData(
                label="Fetch User",
                tool_kind="openapi",
                openapi_spec_url="https://api.example.com/openapi.json",
                operation_name="get_user",
                static_params={"user_id": "{{input.uid}}"},
            )
        )
        res1 = await executor(node, {"input": {"uid": "u1"}, "last_output": "", "context": {}})
        res2 = await executor(node, {"input": {"uid": "u2"}, "last_output": "", "context": {}})

    assert spec_fetch_count == 1
    assert invoked_paths == [
        "https://api.example.com/v1/users/u1",
        "https://api.example.com/v1/users/u2",
    ]
    assert res1["tool_kind"] == "openapi"
    assert res1["operation"] == "get_user"
    assert res1["ok"] is True
    assert res1["output"] == {"user": "u1"}
    assert res2["output"] == {"user": "u2"}


@pytest.mark.asyncio
async def test_tool_executor_http_resolves_templates_and_rejects_non_http_urls() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"echo": json.loads(request.content.decode("utf-8"))})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(None, tenant_id, workspace_id, http_client=client)
        ok_node = _make_tool_node(
            ToolNodeData(
                label="Webhook",
                tool_kind="http",
                static_params={
                    "url": "https://hooks.example.com/items/{{input.id}}",
                    "method": "post",
                    "params": {"src": "{{context.source}}"},
                    "headers": {"X-Trace": "{{input.trace}}"},
                    "body": {"msg": "{{last_output}}"},
                },
            )
        )
        res = await executor(
            ok_node,
            {
                "input": {"id": "7", "trace": "tr-1"},
                "context": {"source": "workflow"},
                "last_output": "hello",
            },
        )

        bad_node = _make_tool_node(
            ToolNodeData(
                label="Bad Scheme",
                tool_kind="http",
                static_params={"url": "file:///etc/passwd"},
            )
        )
        with pytest.raises(ValueError, match="Unsupported or invalid URL"):
            await executor(bad_node, {"input": {}, "context": {}, "last_output": ""})

    assert len(captured) == 1
    req = captured[0]
    assert req.method == "POST"
    assert str(req.url) == "https://hooks.example.com/items/7?src=workflow"
    assert req.headers["x-trace"] == "tr-1"
    assert res == {
        "tool_kind": "http",
        "status_code": 200,
        "ok": True,
        "output": {"echo": {"msg": "hello"}},
    }


@pytest.mark.asyncio
async def test_tool_executor_rag_returns_expected_shape() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    doc_id = uuid4()
    col_id = uuid4()
    calls: list[tuple[str, int, list[UUID]]] = []

    async def fake_retriever(query: str, top_k: int, collection_ids: list[UUID]) -> list[RetrievedChunk]:
        calls.append((query, top_k, collection_ids))
        return [
            RetrievedChunk(
                document_id=doc_id,
                collection_id=col_id,
                filename="guide.pdf",
                chunk_index=0,
                content="Important policy text",
                score=0.92,
            )
        ]

    executor = build_tool_executor(None, tenant_id, workspace_id, rag_retriever=fake_retriever)
    node = _make_tool_node(
        ToolNodeData(
            label="Search Docs",
            tool_kind="rag",
            rag_top_k=3,
            rag_collection_ids=[col_id],
        )
    )
    res = await executor(node, {"input": {}, "last_output": "refund policy", "context": {}})

    assert calls == [("refund policy", 3, [col_id])]
    assert res["tool_kind"] == "rag"
    assert res["chunk_count"] == 1
    assert res["chunks"] == [
        {
            "document_id": str(doc_id),
            "collection_id": str(col_id),
            "filename": "guide.pdf",
            "chunk_index": 0,
            "content": "Important policy text",
            "score": 0.92,
        }
    ]
    assert "[Source: guide.pdf (chunk 0)]" in res["output"]
    assert "Important policy text" in res["output"]


@pytest.mark.asyncio
async def test_default_agent_tool_provider_caches_filters_and_routes_calls() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    secret = "mcp-secret-token-abc"
    server = _make_mcp_server(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        auth_headers={"X-API-Key": secret},
    )
    db = _FakeAsyncSession([server])
    list_calls = 0
    call_headers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal list_calls
        body = json.loads(request.content.decode("utf-8"))
        if body["method"] == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "serverInfo": {"name": "mock-mcp", "version": "1.0"},
                    },
                },
            )
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        if body["method"] == "tools/list":
            list_calls += 1
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "search_crm",
                                "description": "Search CRM",
                                "inputSchema": {"type": "object", "properties": {}},
                            },
                            {
                                "name": "delete_crm",
                                "description": "Delete CRM",
                                "inputSchema": {"type": "object", "properties": {}},
                            },
                        ]
                    },
                },
            )
        call_headers.append(request.headers.get("x-api-key", ""))
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"ok": True, "args": body["params"]["arguments"]},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = build_agent_tool_provider(db, tenant_id, workspace_id, http_client=client)  # type: ignore[arg-type]
        assert isinstance(provider, DefaultAgentToolProvider)

        tools_first = await provider.list_tools(
            [server.id, server.id],
            allowed_tool_names=["search_crm"],
        )
        tools_second = await provider.list_tools([server.id])

        call_result = await provider.call_tool("search_crm", {"q": "acme"})

        with pytest.raises(ValueError, match="not bound to any active MCP server"):
            await provider.call_tool("unknown_tool", {})

    assert list_calls == 1
    assert [t.name for t in tools_first] == ["search_crm"]
    assert [t.name for t in tools_second] == ["search_crm", "delete_crm"]
    assert call_headers == [secret]
    assert call_result == {"tool": "search_crm", "output": {"ok": True, "args": {"q": "acme"}}}


@pytest.mark.asyncio
async def test_tool_executor_http_bearer_auth_and_no_static_params_mutation() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    key_id = uuid4()
    decrypted_secret = "sk-live-secret-bearer-999"
    resolved_ids: list[UUID | None] = []
    captured_requests: list[httpx.Request] = []

    async def fake_resolver(api_key_id: UUID | None) -> str | None:
        resolved_ids.append(api_key_id)
        return decrypted_secret if api_key_id == key_id else None

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(200, json={"ok": True})

    original_static_params: dict[str, Any] = {
        "url": "https://api.example.com/data",
        "method": "GET",
        "headers": {"Authorization": "Bearer stale", "X-Custom": "keep-me"},
    }
    node = _make_tool_node(
        ToolNodeData(
            label="Authed HTTP",
            tool_kind="http",
            auth_api_key_id=key_id,
            auth_header_name="Authorization",
            auth_scheme="bearer",
            static_params=original_static_params,
        )
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(
            None,
            tenant_id,
            workspace_id,
            api_key_resolver=fake_resolver,
            http_client=client,
        )
        res = await executor(node, {"input": {}, "last_output": "", "context": {}})

    assert resolved_ids == [key_id]
    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.headers["authorization"] == f"Bearer {decrypted_secret}"
    assert req.headers["x-custom"] == "keep-me"
    assert node.data.static_params["headers"]["Authorization"] == "Bearer stale"
    assert res["ok"] is True


@pytest.mark.asyncio
async def test_tool_executor_http_raw_auth_custom_header() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    key_id = uuid4()
    decrypted_secret = "raw-api-key-value-123"
    captured_requests: list[httpx.Request] = []

    async def fake_resolver(api_key_id: UUID | None) -> str | None:
        return decrypted_secret if api_key_id == key_id else None

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(200, json={"ok": True})

    node = _make_tool_node(
        ToolNodeData(
            label="Raw Key HTTP",
            tool_kind="http",
            auth_api_key_id=key_id,
            auth_header_name="X-API-Key",
            auth_scheme="raw",
            static_params={"url": "https://api.example.com/raw", "method": "GET"},
        )
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(
            None,
            tenant_id,
            workspace_id,
            api_key_resolver=fake_resolver,
            http_client=client,
        )
        await executor(node, {"input": {}, "last_output": "", "context": {}})

    assert len(captured_requests) == 1
    assert captured_requests[0].headers["x-api-key"] == decrypted_secret
    assert "authorization" not in captured_requests[0].headers


@pytest.mark.asyncio
async def test_tool_executor_openapi_passes_auth_headers_to_spec_fetch_and_invocation() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    key_id = uuid4()
    decrypted_secret = "openapi-token-777"
    spec_auth_headers: list[str | None] = []
    invoke_auth_headers: list[str | None] = []

    async def fake_resolver(api_key_id: UUID | None) -> str | None:
        return decrypted_secret if api_key_id == key_id else None

    spec_doc = {
        "openapi": "3.0.0",
        "servers": [{"url": "https://api.example.com/v1"}],
        "paths": {
            "/items": {
                "get": {
                    "operationId": "list_items",
                    "summary": "List items",
                }
            }
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            spec_auth_headers.append(request.headers.get("authorization"))
            return httpx.Response(200, json=spec_doc)
        invoke_auth_headers.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"items": []})

    node = _make_tool_node(
        ToolNodeData(
            label="Authed OpenAPI",
            tool_kind="openapi",
            openapi_spec_url="https://api.example.com/openapi.json",
            operation_name="list_items",
            auth_api_key_id=key_id,
            auth_header_name="Authorization",
            auth_scheme="bearer",
        )
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(
            None,
            tenant_id,
            workspace_id,
            api_key_resolver=fake_resolver,
            http_client=client,
        )
        res = await executor(node, {"input": {}, "last_output": "", "context": {}})

    assert spec_auth_headers == [f"Bearer {decrypted_secret}"]
    assert invoke_auth_headers == [f"Bearer {decrypted_secret}"]
    assert res["ok"] is True


@pytest.mark.asyncio
async def test_tool_executor_auth_scheme_none_does_not_inject_header_or_call_resolver() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    key_id = uuid4()
    resolver_called = False
    captured_requests: list[httpx.Request] = []

    async def fake_resolver(api_key_id: UUID | None) -> str | None:
        nonlocal resolver_called
        resolver_called = True
        return "should-not-be-used"

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(200, json={"ok": True})

    node = _make_tool_node(
        ToolNodeData(
            label="No Auth HTTP",
            tool_kind="http",
            auth_api_key_id=key_id,
            auth_header_name="Authorization",
            auth_scheme="none",
            static_params={"url": "https://api.example.com/public", "method": "GET"},
        )
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(
            None,
            tenant_id,
            workspace_id,
            api_key_resolver=fake_resolver,
            http_client=client,
        )
        await executor(node, {"input": {}, "last_output": "", "context": {}})

    assert resolver_called is False
    assert len(captured_requests) == 1
    assert "authorization" not in captured_requests[0].headers
