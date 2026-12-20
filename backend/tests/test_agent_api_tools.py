"""Tests for autonomous OpenAPI and custom HTTP tool calling in AgentNode."""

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
from app.engine.llm import LLMCallResult, LLMToolCall
from app.engine.mcp_client import DynamicToolSpec
from app.engine.nodes import ExecutionRuntime, build_agent_node
from app.engine.tool_runtime import DefaultAgentToolProvider, build_agent_tool_provider
from app.schemas.workflow import (
    AgentHttpToolSpec,
    AgentNode,
    AgentOpenApiToolBinding,
)


class _FakeResult:
    def __init__(self, row: Any) -> None:
        self._row = row

    def scalar_one_or_none(self) -> Any:
        return self._row


class _FakeAsyncSession:
    """Minimal AsyncSession double filtering McpServer records by tenant/workspace/active."""

    def __init__(self, servers: list[McpServer]) -> None:
        self._servers = servers

    async def execute(self, statement: Any) -> _FakeResult:
        compiled = statement.compile()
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
    endpoint: str,
    auth_headers: dict[str, str] | None = None,
) -> McpServer:
    encrypted = (
        encrypt_secret(json.dumps(auth_headers), aad=str(tenant_id))
        if auth_headers is not None
        else None
    )
    return McpServer(
        id=uuid4(),
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        name="Test MCP",
        transport="sse",
        endpoint_or_command=endpoint,
        encrypted_auth_headers=encrypted,
        is_active=True,
    )


class _SequencedLLM:
    def __init__(self, responses: list[LLMCallResult]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def acomplete(
        self,
        *,
        provider: str,
        model: str,
        messages: list[dict[str, Any]],
        api_key: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMCallResult:
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": tools,
            }
        )
        assert self._responses, "SequencedLLM ran out of responses"
        return self._responses.pop(0)


def _initial_state(prompt: str = "Run tools") -> dict[str, Any]:
    return {
        "input": {"prompt": prompt},
        "last_output": prompt,
        "messages": [{"role": "user", "content": prompt}],
        "context": {},
        "total_tokens": 0,
        "total_cost_usd": 0.0,
    }


@pytest.mark.asyncio
async def test_agent_node_calls_openapi_get_and_post_operations() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    key_id = uuid4()
    secret = "sk-openapi-secret-123"
    seen_requests: list[tuple[str, str, str | None, Any]] = []
    spec_fetches = 0

    spec_doc = {
        "openapi": "3.0.0",
        "servers": [{"url": "https://api.example.com/v1"}],
        "paths": {
            "/users/{user_id}": {
                "get": {
                    "operationId": "get_user",
                    "summary": "Get user by ID",
                    "parameters": [
                        {
                            "name": "user_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string"},
                        },
                        {
                            "name": "include_roles",
                            "in": "query",
                            "required": False,
                            "schema": {"type": "boolean"},
                        },
                    ],
                }
            },
            "/users": {
                "post": {
                    "operationId": "create_user",
                    "summary": "Create a user",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {"name": {"type": "string"}},
                                }
                            }
                        },
                    },
                }
            },
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal spec_fetches
        if request.url.path == "/openapi.json":
            spec_fetches += 1
            seen_requests.append(
                (request.method, str(request.url), request.headers.get("authorization"), None)
            )
            return httpx.Response(200, json=spec_doc)
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        seen_requests.append(
            (request.method, str(request.url), request.headers.get("authorization"), body)
        )
        return httpx.Response(200, json={"ok": True, "url": str(request.url)})

    async def resolve_key(api_key_id: UUID | None) -> str | None:
        return secret if api_key_id == key_id else None

    node = AgentNode(
        id="agent_oa",
        type="agent",
        position={"x": 0, "y": 0},
        data={
            "label": "OpenAPI Agent",
            "openapi_tools": [
                AgentOpenApiToolBinding(
                    spec_url="https://api.example.com/openapi.json",
                    auth_api_key_id=key_id,
                    auth_header_name="Authorization",
                    auth_scheme="bearer",
                )
            ],
        },
    )

    llm = _SequencedLLM(
        [
            LLMCallResult(
                content="",
                model="deepseek/deepseek-chat",
                prompt_tokens=40,
                completion_tokens=10,
                total_tokens=50,
                estimated_cost_usd=0.001,
                tool_calls=(
                    LLMToolCall(
                        id="c1",
                        name="get_user",
                        arguments={"user_id": "42", "include_roles": True},
                    ),
                    LLMToolCall(
                        id="c2",
                        name="create_user",
                        arguments={"body": {"name": "Alice"}},
                    ),
                ),
            ),
            LLMCallResult(
                content="Fetched and created user.",
                model="deepseek/deepseek-chat",
                prompt_tokens=60,
                completion_tokens=10,
                total_tokens=70,
                estimated_cost_usd=0.001,
            ),
        ]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = build_agent_tool_provider(
            _FakeAsyncSession([]),  # type: ignore[arg-type]
            tenant_id,
            workspace_id,
            http_client=client,
            api_key_resolver=resolve_key,
        )
        assert isinstance(provider, DefaultAgentToolProvider)
        runtime = ExecutionRuntime(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            llm_client=llm,
            api_key_resolver=resolve_key,
            agent_tool_provider=provider,
        )
        result = await build_agent_node(node, runtime)(_initial_state())

    assert spec_fetches == 1
    assert result["last_output"] == "Fetched and created user."
    assert result["step_metrics"][0]["tool_names"] == ["get_user", "create_user"]
    assert seen_requests[0] == (
        "GET",
        "https://api.example.com/openapi.json",
        f"Bearer {secret}",
        None,
    )
    assert seen_requests[1][0] == "GET"
    assert seen_requests[1][1] == "https://api.example.com/v1/users/42?include_roles=true"
    assert seen_requests[1][2] == f"Bearer {secret}"
    assert seen_requests[2] == (
        "POST",
        "https://api.example.com/v1/users",
        f"Bearer {secret}",
        {"name": "Alice"},
    )
    assert secret not in json.dumps(result)


@pytest.mark.asyncio
async def test_agent_node_calls_custom_http_tools_path_query_and_body() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    key_id = uuid4()
    secret = "http-raw-secret-999"
    captured: list[tuple[str, str, dict[str, str], Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured.append(
            (request.method, str(request.url), dict(request.headers), body)
        )
        return httpx.Response(200, json={"status": "done"})

    async def resolve_key(api_key_id: UUID | None) -> str | None:
        return secret if api_key_id == key_id else None

    node = AgentNode(
        id="agent_http",
        type="agent",
        position={"x": 0, "y": 0},
        data={
            "label": "HTTP Agent",
            "http_tools": [
                AgentHttpToolSpec(
                    name="get_ticket",
                    description="Get ticket by id",
                    method="GET",
                    url="https://tickets.example.com/api/{id}",
                    headers={"X-API-Key": "stale", "X-Custom": "keep"},
                    auth_api_key_id=key_id,
                    auth_header_name="X-API-Key",
                    auth_scheme="raw",
                ),
                AgentHttpToolSpec(
                    name="update_ticket",
                    description="Patch ticket",
                    method="PATCH",
                    url="https://tickets.example.com/api/{id}",
                    auth_api_key_id=key_id,
                    auth_header_name="X-API-Key",
                    auth_scheme="raw",
                ),
                AgentHttpToolSpec(
                    name="delete_ticket",
                    description="Delete ticket",
                    method="DELETE",
                    url="https://tickets.example.com/api/{id}",
                ),
            ],
        },
    )

    llm = _SequencedLLM(
        [
            LLMCallResult(
                content="",
                model="deepseek/deepseek-chat",
                prompt_tokens=30,
                completion_tokens=10,
                total_tokens=40,
                estimated_cost_usd=0.001,
                tool_calls=(
                    LLMToolCall(
                        id="h1",
                        name="get_ticket",
                        arguments={"id": "T-1", "verbose": True},
                    ),
                    LLMToolCall(
                        id="h2",
                        name="update_ticket",
                        arguments={"id": "T-1", "status": "closed"},
                    ),
                    LLMToolCall(
                        id="h3",
                        name="delete_ticket",
                        arguments={"id": "T-2", "hard": "true"},
                    ),
                ),
            ),
            LLMCallResult(
                content="HTTP calls complete.",
                model="deepseek/deepseek-chat",
                prompt_tokens=30,
                completion_tokens=10,
                total_tokens=40,
                estimated_cost_usd=0.001,
            ),
        ]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = build_agent_tool_provider(
            _FakeAsyncSession([]),  # type: ignore[arg-type]
            tenant_id,
            workspace_id,
            http_client=client,
            api_key_resolver=resolve_key,
        )
        runtime = ExecutionRuntime(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            llm_client=llm,
            api_key_resolver=resolve_key,
            agent_tool_provider=provider,
        )
        result = await build_agent_node(node, runtime)(_initial_state())

        with pytest.raises(ValueError, match="Missing required path parameter 'id'"):
            await provider.call_tool("get_ticket", {"verbose": True})

    assert result["last_output"] == "HTTP calls complete."
    assert len(captured) == 3

    assert captured[0][0] == "GET"
    assert captured[0][1] == "https://tickets.example.com/api/T-1?verbose=true"
    assert captured[0][2]["x-api-key"] == secret
    assert captured[0][2]["x-custom"] == "keep"
    assert captured[0][3] is None

    assert captured[1][0] == "PATCH"
    assert captured[1][1] == "https://tickets.example.com/api/T-1"
    assert captured[1][2]["x-api-key"] == secret
    assert captured[1][3] == {"status": "closed"}

    assert captured[2][0] == "DELETE"
    assert captured[2][1] == "https://tickets.example.com/api/T-2?hard=true"
    assert captured[2][3] is None
    assert secret not in json.dumps(result)


@pytest.mark.asyncio
async def test_agent_node_mixed_mcp_openapi_http_and_duplicate_name_disambiguation() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    oa_key_id = uuid4()
    http_key_id = uuid4()
    mcp_secret = "mcp-tok-aaa"
    oa_secret = "oa-tok-bbb"
    http_secret = "http-tok-ccc"

    server = _make_mcp_server(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        endpoint="https://mcp.example.com/rpc",
        auth_headers={"Authorization": f"Bearer {mcp_secret}"},
    )
    db = _FakeAsyncSession([server])

    spec_doc = {
        "openapi": "3.0.0",
        "servers": [{"url": "https://oa.example.com"}],
        "paths": {
            "/user": {
                "get": {
                    "operationId": "get_user",
                    "summary": "OpenAPI get_user",
                }
            }
        },
    }
    hits: dict[str, tuple[str, str | None]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://mcp.example.com/rpc":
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
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {
                            "tools": [
                                {
                                    "name": "get_user",
                                    "description": "MCP get_user",
                                    "inputSchema": {"type": "object", "properties": {}},
                                }
                            ]
                        },
                    },
                )
            hits["mcp"] = (str(request.url), request.headers.get("authorization"))
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body["id"], "result": {"source": "mcp"}},
            )
        if str(request.url) == "https://oa.example.com/openapi.json":
            return httpx.Response(200, json=spec_doc)
        if str(request.url) == "https://oa.example.com/user":
            hits["openapi"] = (str(request.url), request.headers.get("authorization"))
            return httpx.Response(200, json={"source": "openapi"})
        if str(request.url) == "https://http.example.com/user":
            hits["http"] = (str(request.url), request.headers.get("authorization"))
            return httpx.Response(200, json={"source": "http"})
        raise AssertionError(f"Unexpected URL: {request.url}")

    async def resolve_key(api_key_id: UUID | None) -> str | None:
        if api_key_id == oa_key_id:
            return oa_secret
        if api_key_id == http_key_id:
            return http_secret
        return None

    node = AgentNode(
        id="agent_mixed",
        type="agent",
        position={"x": 0, "y": 0},
        data={
            "label": "Mixed Agent",
            "mcp_server_ids": [server.id],
            "openapi_tools": [
                AgentOpenApiToolBinding(
                    spec_url="https://oa.example.com/openapi.json",
                    auth_api_key_id=oa_key_id,
                    auth_scheme="bearer",
                )
            ],
            "http_tools": [
                AgentHttpToolSpec(
                    name="get_user",
                    description="HTTP get_user",
                    method="GET",
                    url="https://http.example.com/user",
                    auth_api_key_id=http_key_id,
                    auth_scheme="bearer",
                )
            ],
        },
    )

    llm = _SequencedLLM(
        [
            LLMCallResult(
                content="",
                model="deepseek/deepseek-chat",
                prompt_tokens=30,
                completion_tokens=10,
                total_tokens=40,
                estimated_cost_usd=0.001,
                tool_calls=(
                    LLMToolCall(id="m1", name="get_user", arguments={}),
                    LLMToolCall(id="m2", name="get_user__2", arguments={}),
                    LLMToolCall(id="m3", name="get_user__3", arguments={}),
                ),
            ),
            LLMCallResult(
                content="All three called.",
                model="deepseek/deepseek-chat",
                prompt_tokens=30,
                completion_tokens=10,
                total_tokens=40,
                estimated_cost_usd=0.001,
            ),
        ]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = build_agent_tool_provider(
            db,  # type: ignore[arg-type]
            tenant_id,
            workspace_id,
            http_client=client,
            api_key_resolver=resolve_key,
        )
        runtime = ExecutionRuntime(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            llm_client=llm,
            api_key_resolver=resolve_key,
            agent_tool_provider=provider,
        )
        result = await build_agent_node(node, runtime)(_initial_state())

    tool_names = [t["function"]["name"] for t in llm.calls[0]["tools"]]
    assert tool_names == ["get_user", "get_user__2", "get_user__3"]
    assert hits["mcp"] == ("https://mcp.example.com/rpc", f"Bearer {mcp_secret}")
    assert hits["openapi"] == ("https://oa.example.com/user", f"Bearer {oa_secret}")
    assert hits["http"] == ("https://http.example.com/user", f"Bearer {http_secret}")
    assert result["last_output"] == "All three called."
    dumped = json.dumps(result)
    assert mcp_secret not in dumped
    assert oa_secret not in dumped
    assert http_secret not in dumped


@pytest.mark.asyncio
async def test_secret_redacted_from_error_outputs_metrics_and_context() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    key_id = uuid4()
    secret = "sk-top-secret-should-never-leak"

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Upstream rejected token {secret}")

    async def resolve_key(api_key_id: UUID | None) -> str | None:
        return secret if api_key_id == key_id else None

    node = AgentNode(
        id="agent_err",
        type="agent",
        position={"x": 0, "y": 0},
        data={
            "label": "Error Agent",
            "http_tools": [
                AgentHttpToolSpec(
                    name="fail_call",
                    description="Fails echoing secret",
                    method="GET",
                    url="https://fail.example.com/check",
                    auth_api_key_id=key_id,
                    auth_scheme="bearer",
                )
            ],
        },
    )

    llm = _SequencedLLM(
        [
            LLMCallResult(
                content="",
                model="deepseek/deepseek-chat",
                prompt_tokens=20,
                completion_tokens=10,
                total_tokens=30,
                estimated_cost_usd=0.001,
                tool_calls=(LLMToolCall(id="e1", name="fail_call", arguments={}),),
            ),
            LLMCallResult(
                content="Tool failed safely.",
                model="deepseek/deepseek-chat",
                prompt_tokens=20,
                completion_tokens=10,
                total_tokens=30,
                estimated_cost_usd=0.001,
            ),
        ]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = build_agent_tool_provider(
            _FakeAsyncSession([]),  # type: ignore[arg-type]
            tenant_id,
            workspace_id,
            http_client=client,
            api_key_resolver=resolve_key,
        )
        runtime = ExecutionRuntime(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            llm_client=llm,
            api_key_resolver=resolve_key,
            agent_tool_provider=provider,
        )
        result = await build_agent_node(node, runtime)(_initial_state())

    tool_msg = llm.calls[1]["messages"][-1]
    assert secret not in tool_msg["content"]
    assert "[REDACTED]" in tool_msg["content"]
    assert secret not in json.dumps(result["step_metrics"])
    assert secret not in json.dumps(result["context"])


@pytest.mark.asyncio
async def test_backward_compat_mock_provider_with_only_list_tools() -> None:
    server_id = uuid4()

    class OnlyListToolsProvider:
        def __init__(self) -> None:
            self.called = False

        async def list_tools(
            self,
            mcp_server_ids: list[UUID],
            allowed_tool_names: list[str] | None = None,
        ) -> list[DynamicToolSpec]:
            self.called = True
            return [
                DynamicToolSpec(
                    name="ping",
                    description="Ping",
                    parameters_schema={"type": "object", "properties": {}},
                    source_kind="mcp",
                )
            ]

        async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            return {"pong": True}

    provider = OnlyListToolsProvider()
    llm = _SequencedLLM(
        [
            LLMCallResult(
                content="Done",
                model="deepseek/deepseek-chat",
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                estimated_cost_usd=0.001,
            )
        ]
    )
    node = AgentNode(
        id="agent_legacy",
        type="agent",
        position={"x": 0, "y": 0},
        data={"label": "Legacy Agent", "mcp_server_ids": [server_id]},
    )
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        agent_tool_provider=provider,
    )
    result = await build_agent_node(node, runtime)(_initial_state())
    assert provider.called is True
    assert result["last_output"] == "Done"


@pytest.mark.asyncio
async def test_mcp_header_secret_redacted_on_list_and_call_errors() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    secret = "mcp-header-secret-777"
    server = _make_mcp_server(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        endpoint="https://mcp-err.example.com/rpc",
        auth_headers={"Authorization": f"Bearer {secret}"},
    )
    db = _FakeAsyncSession([server])

    def fail_on_list(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Rejected header Bearer {secret} and token {secret}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_on_list)) as client:
        provider = build_agent_tool_provider(
            db,  # type: ignore[arg-type]
            tenant_id,
            workspace_id,
            http_client=client,
        )
        with pytest.raises(RuntimeError) as exc_info:
            await provider.list_tools([server.id])
        assert secret not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)

    def fail_on_call(request: httpx.Request) -> httpx.Response:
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
                        "serverInfo": {"name": "mock", "version": "1.0"},
                    },
                },
            )
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        if body["method"] == "tools/list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "boom",
                                "description": "Fails",
                                "inputSchema": {"type": "object", "properties": {}},
                            }
                        ]
                    },
                },
            )
        raise httpx.ConnectError(f"Call failed with {secret}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_on_call)) as client:
        provider = build_agent_tool_provider(
            db,  # type: ignore[arg-type]
            tenant_id,
            workspace_id,
            http_client=client,
        )
        await provider.list_tools([server.id])
        with pytest.raises(RuntimeError) as exc_info:
            await provider.call_tool("boom", {})
        assert secret not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)


@pytest.mark.asyncio
async def test_openapi_fetch_preserves_value_error_when_no_secret_echoed() -> None:
    provider = build_agent_tool_provider(
        _FakeAsyncSession([]),  # type: ignore[arg-type]
        uuid4(),
        uuid4(),
    )
    binding = AgentOpenApiToolBinding(spec_url="file:///etc/passwd")
    with pytest.raises(ValueError, match="Unsupported or invalid URL"):
        await provider.list_agent_tools([], openapi_tools=[binding])


@pytest.mark.asyncio
async def test_http_tools_disambiguate_by_static_headers_and_dedupe_collected() -> None:
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("x-tenant-mode")))
        return httpx.Response(200, json={"ok": True})

    spec_a = AgentHttpToolSpec(
        name="fetch_org",
        description="Fetch org A",
        method="GET",
        url="https://api.example.com/orgs/{org}/repos/{org}",
        headers={"X-Tenant-Mode": "alpha"},
    )
    spec_b = AgentHttpToolSpec(
        name="fetch_org",
        description="Fetch org B",
        method="GET",
        url="https://api.example.com/orgs/{org}/repos/{org}",
        headers={"X-Tenant-Mode": "beta"},
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = build_agent_tool_provider(
            _FakeAsyncSession([]),  # type: ignore[arg-type]
            uuid4(),
            uuid4(),
            http_client=client,
        )
        # Include spec_a twice to verify `collected` is deduplicated.
        specs = await provider.list_agent_tools([], http_tools=[spec_a, spec_a, spec_b])
        assert [s.name for s in specs] == ["fetch_org", "fetch_org__2"]

        await provider.call_tool("fetch_org", {"org": "acme"})
        await provider.call_tool("fetch_org__2", {"org": "globex"})

    assert seen == [
        ("https://api.example.com/orgs/acme/repos/acme", "alpha"),
        ("https://api.example.com/orgs/globex/repos/globex", "beta"),
    ]

