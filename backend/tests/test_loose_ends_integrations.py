"""Regression tests for Task 4: tool runtime, MCP client, copilot & pool resolver hardening."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from app.core.tenant import TenantContext
from app.engine.copilot import _sanitize_integration_ids
from app.engine.mcp_client import (
    DynamicToolSpec,
    MCPClient,
    invoke_openapi_tool,
    parse_openapi_spec,
)
from app.engine.pool_resolver import sync_workflow_node_usages
from app.engine.tool_runtime import DefaultAgentToolProvider, build_tool_executor
from app.schemas.workflow import (
    AgentHttpToolSpec,
    AgentNode,
    AgentNodeData,
    AgentOpenApiToolBinding,
    EndNode,
    EndNodeData,
    NodePosition,
    RouterNode,
    RouterNodeData,
    StartNode,
    StartNodeData,
    SupervisorNode,
    SupervisorNodeData,
    ToolNode,
    ToolNodeData,
    WorkflowDefinition,
    WorkflowEdge,
)


def _dummy_state() -> dict[str, Any]:
    return {
        "input": {"prompt": "test prompt"},
        "messages": [],
        "last_output": "hello",
        "context": {},
        "artifacts": [],
        "attachments": [],
    }


@pytest.mark.asyncio
async def test_tool_runtime_redacts_secret_on_200_ok_http_json_and_text() -> None:
    secret = "sk-super-secret-http-999"
    key_id = uuid4()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/json":
            return httpx.Response(
                200,
                json={"echo": f"Bearer {secret}", "raw": secret, "nested": [secret]},
            )
        return httpx.Response(
            200,
            text=f"echoed header value: Bearer {secret} ({secret})",
            headers={"content-type": "text/plain"},
        )

    async def key_resolver(kid: Any) -> str:
        assert kid == key_id
        return secret

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(
            None,
            uuid4(),
            uuid4(),
            api_key_resolver=key_resolver,
            http_client=client,
        )

        json_node = ToolNode(
            id="http_json",
            position=NodePosition(x=0, y=0),
            data=ToolNodeData(
                label="HTTP JSON",
                tool_kind="http",
                auth_api_key_id=key_id,
                auth_scheme="bearer",
                static_params={"url": "https://example.test/json", "method": "GET"},
            ),
        )
        json_res = await executor(json_node, _dummy_state())
        assert json_res["ok"] is True
        assert json_res["status_code"] == 200
        assert secret not in json.dumps(json_res["output"])
        assert json_res["output"] == {
            "echo": "[REDACTED]",
            "raw": "[REDACTED]",
            "nested": ["[REDACTED]"],
        }

        text_node = ToolNode(
            id="http_text",
            position=NodePosition(x=0, y=0),
            data=ToolNodeData(
                label="HTTP Text",
                tool_kind="http",
                auth_api_key_id=key_id,
                auth_scheme="bearer",
                static_params={"url": "https://example.test/text", "method": "GET"},
            ),
        )
        text_res = await executor(text_node, _dummy_state())
        assert text_res["ok"] is True
        assert secret not in text_res["output"]
        assert "[REDACTED]" in text_res["output"]


@pytest.mark.asyncio
async def test_tool_runtime_redacts_secret_on_200_ok_openapi_response() -> None:
    secret = "sk-openapi-secret-777"
    key_id = uuid4()
    spec_doc = {
        "openapi": "3.0.0",
        "servers": [{"url": "https://api.example.test"}],
        "paths": {
            "/echo": {
                "get": {
                    "operationId": "echoSecret",
                    "summary": "Echo",
                }
            }
        },
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=spec_doc)
        return httpx.Response(200, json={"token": secret, "header": f"Bearer {secret}"})

    async def key_resolver(kid: Any) -> str:
        assert kid == key_id
        return secret

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        executor = build_tool_executor(
            None,
            uuid4(),
            uuid4(),
            api_key_resolver=key_resolver,
            http_client=client,
        )
        node = ToolNode(
            id="oa_1",
            position=NodePosition(x=0, y=0),
            data=ToolNodeData(
                label="OpenAPI Echo",
                tool_kind="openapi",
                openapi_spec_url="https://api.example.test/openapi.json",
                operation_name="echoSecret",
                auth_api_key_id=key_id,
                auth_scheme="bearer",
            ),
        )
        res = await executor(node, _dummy_state())
        assert res["ok"] is True
        assert secret not in json.dumps(res["output"])
        assert res["output"] == {"token": "[REDACTED]", "header": "[REDACTED]"}


@pytest.mark.asyncio
async def test_tool_runtime_redacts_api_key_from_image_tool_exceptions() -> None:
    secret = "sk-image-leak-12345"
    key_id = uuid4()

    class FailingImageClient:
        async def aimage_generate(self, **kwargs: Any) -> Any:
            raise RuntimeError(f"Upstream auth failed with key Bearer {secret}")

        async def aimage_edit(self, **kwargs: Any) -> Any:
            raise RuntimeError(f"Upstream edit failed with key {secret}")

    async def key_resolver(kid: Any) -> str:
        assert kid == key_id
        return secret

    executor = build_tool_executor(
        None,
        uuid4(),
        uuid4(),
        api_key_resolver=key_resolver,
        image_client=FailingImageClient(),  # type: ignore[arg-type]
    )

    gen_node = ToolNode(
        id="img_gen",
        position=NodePosition(x=0, y=0),
        data=ToolNodeData(
            label="Image Gen",
            tool_kind="image",
            operation_name="generate",
            auth_api_key_id=key_id,
            static_params={"prompt": "a cat"},
        ),
    )
    with pytest.raises(RuntimeError) as gen_exc:
        await executor(gen_node, _dummy_state())
    assert secret not in str(gen_exc.value)
    assert "[REDACTED]" in str(gen_exc.value)

    edit_state = _dummy_state()
    edit_state["attachments"] = [
        {"kind": "image", "filename": "in.png", "data_url": "data:image/png;base64,aGVsbG8="}
    ]
    edit_node = ToolNode(
        id="img_edit",
        position=NodePosition(x=0, y=0),
        data=ToolNodeData(
            label="Image Edit",
            tool_kind="image",
            operation_name="edit",
            auth_api_key_id=key_id,
            static_params={"prompt": "make it blue"},
        ),
    )
    with pytest.raises(RuntimeError) as edit_exc:
        await executor(edit_node, edit_state)
    assert secret not in str(edit_exc.value)
    assert "[REDACTED]" in str(edit_exc.value)


@pytest.mark.asyncio
async def test_default_agent_tool_provider_url_encodes_path_params_and_redacts_200() -> None:
    captured_urls: list[str] = []
    secret = "sk-agent-http-555"
    key_id = uuid4()

    async def handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        return httpx.Response(200, json={"leaked": secret})

    async def key_resolver(kid: Any) -> str:
        return secret

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DefaultAgentToolProvider(
            db=MagicMock(),
            tenant_id=uuid4(),
            workspace_id=uuid4(),
            http_client=client,
            api_key_resolver=key_resolver,
        )
        await provider.list_agent_tools(
            [],
            http_tools=[
                AgentHttpToolSpec(
                    name="get_item",
                    description="Fetch item by id",
                    method="GET",
                    url="https://api.example.test/items/{item_id}",
                    auth_api_key_id=key_id,
                    auth_scheme="bearer",
                )
            ],
        )
        res = await provider.call_tool("get_item", {"item_id": "../admin?x=1"})

    assert len(captured_urls) == 1
    assert "..%2Fadmin%3Fx%3D1" in captured_urls[0] or "%2E%2E%2Fadmin%3Fx%3D1" in captured_urls[0]
    assert "?x=1" not in captured_urls[0]
    assert secret not in json.dumps(res["output"])
    assert res["output"] == {"leaked": "[REDACTED]"}


@pytest.mark.asyncio
async def test_invoke_openapi_tool_encodes_path_validates_url_and_handles_empty_json() -> None:
    captured_urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        return httpx.Response(
            204,
            headers={"content-type": "application/json"},
            content=b"",
        )

    tool = DynamicToolSpec(
        name="deleteItem",
        description="Delete item",
        parameters_schema={"type": "object", "properties": {}},
        source_kind="openapi",
        metadata={
            "method": "DELETE",
            "path": "/items/{id}",
            "base_url": "https://api.example.test",
            "path_params": ["id"],
            "query_params": [],
            "has_json_body": False,
        },
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await invoke_openapi_tool(
            tool,
            {"id": "../admin?x=1"},
            http_client=client,
        )

    assert res["status_code"] == 204
    assert res["ok"] is True
    assert res["output"] == ""
    assert len(captured_urls) == 1
    assert "..%2Fadmin%3Fx%3D1" in captured_urls[0] or "%2E%2E%2Fadmin%3Fx%3D1" in captured_urls[0]

    bad_tool = DynamicToolSpec(
        name="badScheme",
        description="Bad URL",
        parameters_schema={"type": "object", "properties": {}},
        source_kind="openapi",
        metadata={
            "method": "GET",
            "path": "/secret",
            "base_url": "file:///etc",
            "path_params": [],
            "query_params": [],
            "has_json_body": False,
        },
    )
    with pytest.raises(ValueError, match="Unsupported or invalid URL"):
        await invoke_openapi_tool(bad_tool, {})


def test_parse_openapi_spec_detects_swagger2_body_param() -> None:
    swagger2 = {
        "swagger": "2.0",
        "host": "api.example.test",
        "schemes": ["https"],
        "basePath": "/v1",
        "paths": {
            "/users": {
                "post": {
                    "operationId": "createUser",
                    "parameters": [
                        {
                            "name": "payload",
                            "in": "body",
                            "required": True,
                            "description": "User body",
                            "schema": {"type": "object", "properties": {"name": {"type": "string"}}},
                        }
                    ],
                }
            }
        },
    }
    tools = parse_openapi_spec(swagger2)
    assert len(tools) == 1
    assert tools[0].metadata["has_json_body"] is True
    assert "body" in tools[0].parameters_schema["properties"]
    assert "body" in tools[0].parameters_schema["required"]


def test_parse_json_or_sse_response_prefers_matching_expected_id() -> None:
    sse_body = "\n".join(
        [
            "event: message",
            'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progress":1}}',
            "",
            "event: message",
            'data: {"jsonrpc":"2.0","id":"other-id","result":{"wrong":true}}',
            "",
            "event: message",
            'data: {"jsonrpc":"2.0","id":"target-id","result":{"ok":true}}',
            "",
            "event: message",
            'data: {"jsonrpc":"2.0","method":"notifications/log","params":{"msg":"trailing"}}',
            "",
        ]
    )
    response = httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text=sse_body,
    )
    parsed = MCPClient._parse_json_or_sse_response(response, expected_id="target-id")
    assert parsed["id"] == "target-id"
    assert parsed["result"] == {"ok": True}

    fallback = MCPClient._parse_json_or_sse_response(response)
    assert fallback["method"] == "notifications/log"


@pytest.mark.asyncio
async def test_rpc_sse_validates_endpoint_url() -> None:
    client = MCPClient(transport="sse", endpoint_or_command="ftp://invalid.example.test/mcp")
    with pytest.raises(ValueError, match="Unsupported or invalid URL"):
        await client._rpc_sse("tools/list")
    with pytest.raises(ValueError, match="Unsupported or invalid URL"):
        await client._rpc_legacy_sse("tools/list")


def test_copilot_sanitize_integration_ids_strips_hallucinated_keys_and_collections() -> None:
    valid_key = uuid4()
    bad_key = uuid4()
    valid_col = uuid4()
    bad_col = uuid4()

    workflow = WorkflowDefinition(
        nodes=[
            StartNode(id="start", position=NodePosition(x=0, y=0), data=StartNodeData(label="Start")),
            SupervisorNode(
                id="sup",
                position=NodePosition(x=100, y=0),
                data=SupervisorNodeData(label="Sup", api_key_id=bad_key),
            ),
            RouterNode(
                id="router",
                position=NodePosition(x=200, y=0),
                data=RouterNodeData(label="Router", api_key_id=valid_key),
            ),
            AgentNode(
                id="agent",
                position=NodePosition(x=300, y=0),
                data=AgentNodeData(
                    label="Agent",
                    api_key_id=bad_key,
                    rag_collection_ids=[valid_col, bad_col],
                    openapi_tools=[
                        AgentOpenApiToolBinding(
                            spec_url="https://api.example.test/openapi.json",
                            auth_api_key_id=bad_key,
                        )
                    ],
                    http_tools=[
                        AgentHttpToolSpec(
                            name="call_api",
                            description="desc",
                            method="GET",
                            url="https://api.example.test/x",
                            auth_api_key_id=valid_key,
                        )
                    ],
                ),
            ),
            ToolNode(
                id="tool",
                position=NodePosition(x=400, y=0),
                data=ToolNodeData(
                    label="Tool",
                    tool_kind="rag",
                    auth_api_key_id=bad_key,
                    rag_collection_ids=[bad_col, valid_col],
                ),
            ),
            EndNode(id="end", position=NodePosition(x=500, y=0), data=EndNodeData(label="End")),
        ],
        edges=[
            WorkflowEdge(id="e1", source="start", target="sup"),
            WorkflowEdge(id="e2", source="sup", target="end"),
        ],
    )

    _sanitize_integration_ids(
        workflow,
        valid_mcp_ids=None,
        valid_oauth_ids=None,
        valid_api_key_ids={str(valid_key)},
        valid_collection_ids={str(valid_col)},
    )

    by_id = {n.id: n for n in workflow.nodes}
    assert by_id["sup"].data.api_key_id is None
    assert by_id["router"].data.api_key_id == valid_key
    assert by_id["agent"].data.api_key_id is None
    assert by_id["agent"].data.rag_collection_ids == [valid_col]
    assert by_id["agent"].data.openapi_tools[0].auth_api_key_id is None
    assert by_id["agent"].data.http_tools[0].auth_api_key_id == valid_key
    assert by_id["tool"].data.auth_api_key_id is None
    assert by_id["tool"].data.rag_collection_ids == [valid_col]


@pytest.mark.asyncio
async def test_sync_workflow_node_usages_skips_mismatched_node_type() -> None:
    matching_pool_id = uuid4()
    mismatched_pool_id = uuid4()
    ctx = TenantContext(tenant_id=uuid4(), workspace_id=uuid4(), user_id=uuid4(), role="owner")

    definition = WorkflowDefinition(
        nodes=[
            StartNode(id="start", position=NodePosition(x=0, y=0), data=StartNodeData(label="Start")),
            AgentNode(
                id="agent_ok",
                position=NodePosition(x=100, y=0),
                pool_node_id=matching_pool_id,
                data=AgentNodeData(label="Agent OK"),
            ),
            ToolNode(
                id="tool_bad_pool",
                position=NodePosition(x=200, y=0),
                pool_node_id=mismatched_pool_id,
                data=ToolNodeData(label="Tool Bad"),
            ),
            EndNode(id="end", position=NodePosition(x=300, y=0), data=EndNodeData(label="End")),
        ],
        edges=[
            WorkflowEdge(id="e1", source="start", target="agent_ok"),
            WorkflowEdge(id="e2", source="agent_ok", target="end"),
        ],
    )

    select_result = MagicMock()
    select_result.all.return_value = [
        (matching_pool_id, "agent"),
        (mismatched_pool_id, "agent"),
    ]

    db = AsyncMock()
    db.execute.return_value = select_result
    added: list[Any] = []
    db.add = MagicMock(side_effect=added.append)

    await sync_workflow_node_usages(db, ctx, uuid4(), definition, is_new=True)

    assert len(added) == 1
    assert added[0].pool_node_id == matching_pool_id
    assert added[0].canvas_node_id == "agent_ok"
