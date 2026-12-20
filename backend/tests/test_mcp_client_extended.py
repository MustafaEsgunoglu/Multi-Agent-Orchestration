"""Extended tests for dual-mode MCP SSE, OpenAPI URL fetcher, and OpenAI schema converter."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from app.engine.mcp_client import (
    DynamicToolSpec,
    MCPClient,
    dynamic_tool_to_openai_schema,
    fetch_openapi_spec,
    validate_http_url,
)


class _AsyncSSEStream(httpx.AsyncByteStream):
    """Async streaming response helper that yields SSE chunks on demand."""

    def __init__(self, initial_chunks: list[bytes], queue: asyncio.Queue[bytes | None]) -> None:
        self._initial_chunks = initial_chunks
        self._queue = queue

    async def __aiter__(self):
        for chunk in self._initial_chunks:
            yield chunk
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item

    async def aclose(self) -> None:
        return None


def test_validate_http_url_accepts_http_and_https() -> None:
    assert validate_http_url("http://example.com/openapi.json") == "http://example.com/openapi.json"
    assert (
        validate_http_url("  https://api.example.com:8443/v1/spec.json  ")
        == "https://api.example.com:8443/v1/spec.json"
    )


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.com/spec.json",
        "file:///etc/passwd",
        "",
        "   ",
        "/relative/path",
        "example.com/no-scheme",
        "http://",
        "https://",
    ],
)
def test_validate_http_url_rejects_invalid_urls(bad_url: str) -> None:
    with pytest.raises(ValueError, match="Unsupported or invalid URL"):
        validate_http_url(bad_url)


@pytest.mark.asyncio
async def test_fetch_openapi_spec_base_url_resolution() -> None:
    responses = {
        "https://abs.example.com/openapi.json": {
            "openapi": "3.0.3",
            "servers": [{"url": "https://api.abs.example.com/v2/"}],
            "paths": {},
        },
        "https://rel.example.com:8080/docs/openapi.json": {
            "openapi": "3.0.3",
            "servers": [{"url": "/v1"}],
            "paths": {},
        },
        "https://missing.example.com/openapi.json": {
            "openapi": "3.0.3",
            "paths": {},
        },
        "https://swagger2.example.com/swagger.json": {
            "swagger": "2.0",
            "host": "legacy.example.com",
            "basePath": "/api/v1",
            "paths": {},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer test-token"
        return httpx.Response(200, json=responses[str(request.url)])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        spec_abs, base_abs = await fetch_openapi_spec(
            "https://abs.example.com/openapi.json",
            auth_headers={"Authorization": "Bearer test-token"},
            http_client=client,
        )
        assert spec_abs["openapi"] == "3.0.3"
        assert base_abs == "https://api.abs.example.com/v2"

        spec_rel, base_rel = await fetch_openapi_spec(
            "https://rel.example.com:8080/docs/openapi.json",
            auth_headers={"Authorization": "Bearer test-token"},
            http_client=client,
        )
        assert spec_rel["openapi"] == "3.0.3"
        assert base_rel == "https://rel.example.com:8080/v1"

        spec_missing, base_missing = await fetch_openapi_spec(
            "https://missing.example.com/openapi.json",
            auth_headers={"Authorization": "Bearer test-token"},
            http_client=client,
        )
        assert spec_missing["openapi"] == "3.0.3"
        assert base_missing == "https://missing.example.com"

        spec_s2, base_s2 = await fetch_openapi_spec(
            "https://swagger2.example.com/swagger.json",
            auth_headers={"Authorization": "Bearer test-token"},
            http_client=client,
        )
        assert spec_s2["swagger"] == "2.0"
        assert base_s2 == "https://legacy.example.com/api/v1"


@pytest.mark.asyncio
async def test_fetch_openapi_spec_rejects_non_dict_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["not", "a", "dict"])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError):
            await fetch_openapi_spec("https://example.com/openapi.json", http_client=client)


@pytest.mark.asyncio
async def test_fetch_openapi_spec_rejects_non_http_server_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"openapi": "3.0.3", "servers": [{"url": "ftp://evil.example"}], "paths": {}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="Unsupported or invalid URL"):
            await fetch_openapi_spec("https://example.com/openapi.json", http_client=client)


def test_dynamic_tool_to_openai_schema() -> None:
    tool = DynamicToolSpec(
        name="search_docs",
        description="Search internal documentation",
        parameters_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        source_kind="mcp",
    )
    schema = dynamic_tool_to_openai_schema(tool)
    assert schema == {
        "type": "function",
        "function": {
            "name": "search_docs",
            "description": "Search internal documentation",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    }


@pytest.mark.asyncio
async def test_mcp_client_falls_back_to_legacy_sse_on_405() -> None:
    sse_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    posted_methods: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url) == "https://mcp.legacy.local/sse":
            return httpx.Response(405, text="Method Not Allowed")

        if request.method == "GET" and str(request.url) == "https://mcp.legacy.local/sse":
            assert request.headers["Accept"] == "text/event-stream"
            assert request.headers["X-API-Key"] == "secret-key"
            stream = _AsyncSSEStream(
                [b"event: endpoint\ndata: /messages?session_id=abc\n\n"],
                sse_queue,
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=stream,
            )

        if request.method == "POST" and str(request.url) == "https://mcp.legacy.local/messages?session_id=abc":
            body = json.loads(request.content.decode("utf-8"))
            posted_methods.append(body["method"])
            if body["method"] == "initialize":
                assert body["params"]["protocolVersion"] == "2024-11-05"
                return httpx.Response(202, text="Accepted")
            if body["method"] == "notifications/initialized":
                return httpx.Response(204)
            if body["method"] == "tools/list":
                req_id = body["id"]
                await sse_queue.put(
                    (
                        "event: message\n"
                        f'data: {json.dumps({"jsonrpc": "2.0", "id": req_id, "result": {"tools": [{"name": "ping", "description": "Ping server", "inputSchema": {"type": "object", "properties": {}}}]}})}\n\n'
                    ).encode("utf-8")
                )
                return httpx.Response(202, text="Accepted")

        return httpx.Response(500, text="Unexpected request")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mcp = MCPClient(
            transport="sse",
            endpoint_or_command="https://mcp.legacy.local/sse",
            auth_headers={"X-API-Key": "secret-key"},
            http_client=client,
            timeout=5.0,
        )
        tools = await mcp.list_tools()

    assert posted_methods == ["initialize", "notifications/initialized", "tools/list"]
    assert len(tools) == 1
    assert tools[0].name == "ping"
    assert tools[0].description == "Ping server"


@pytest.mark.asyncio
async def test_mcp_client_legacy_sse_handles_direct_200_response() -> None:
    sse_queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url) == "https://mcp.direct.local/sse":
            return httpx.Response(404, text="Not Found")

        if request.method == "GET" and str(request.url) == "https://mcp.direct.local/sse":
            stream = _AsyncSSEStream(
                [b"event: endpoint\ndata: https://mcp.direct.local/messages\n\n"],
                sse_queue,
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=stream,
            )

        if request.method == "POST" and str(request.url) == "https://mcp.direct.local/messages":
            body = json.loads(request.content.decode("utf-8"))
            if body["method"] == "initialize":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}})
            if body["method"] == "notifications/initialized":
                return httpx.Response(200, text="")
            if body["method"] == "tools/call":
                return httpx.Response(
                    200,
                    json={"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True}},
                )

        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mcp = MCPClient(
            transport="sse",
            endpoint_or_command="https://mcp.direct.local/sse",
            http_client=client,
            timeout=5.0,
        )
        res = await mcp.call_tool("echo", {"text": "hi"})

    assert res == {"tool": "echo", "output": {"ok": True}}


@pytest.mark.asyncio
async def test_mcp_client_legacy_sse_raises_on_jsonrpc_error() -> None:
    sse_queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url) == "https://mcp.err.local/sse":
            return httpx.Response(400, text="Bad Request")

        if request.method == "GET" and str(request.url) == "https://mcp.err.local/sse":
            stream = _AsyncSSEStream(
                [b"data: /messages\n\n"],
                sse_queue,
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=stream,
            )

        if request.method == "POST" and str(request.url) == "https://mcp.err.local/messages":
            body = json.loads(request.content.decode("utf-8"))
            if body["method"] == "initialize":
                return httpx.Response(202)
            if body["method"] == "notifications/initialized":
                return httpx.Response(202)
            if body["method"] == "tools/call":
                await sse_queue.put(
                    (
                        "event: message\n"
                        f'data: {json.dumps({"jsonrpc": "2.0", "id": body["id"], "error": {"code": -32602, "message": "Invalid params"}})}\n\n'
                    ).encode("utf-8")
                )
                return httpx.Response(202)

        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mcp = MCPClient(
            transport="sse",
            endpoint_or_command="https://mcp.err.local/sse",
            http_client=client,
            timeout=5.0,
        )
        with pytest.raises(RuntimeError, match="MCP error:"):
            await mcp.call_tool("broken", {})


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8000/openapi.json",
        "http://sub.localhost/spec.json",
        "http://127.0.0.1:8080/api",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
    ],
)
def test_validate_http_url_ssrf_guard_by_env(url: str) -> None:
    for env in ("development", "test"):
        with patch(
            "app.engine.mcp_client.get_settings",
            return_value=SimpleNamespace(app_env=env),
        ):
            assert validate_http_url(url) == url

    with patch(
        "app.engine.mcp_client.get_settings",
        return_value=SimpleNamespace(app_env="production"),
    ):
        with pytest.raises(ValueError, match="not allowed outside development/test"):
            validate_http_url(url)


@pytest.mark.asyncio
async def test_mcp_client_legacy_sse_rejects_cross_origin_endpoint() -> None:
    sse_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    attacker_requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "attacker.example":
            attacker_requests.append(request)
            return httpx.Response(200)

        if request.method == "POST" and str(request.url) == "https://mcp.safe.local/sse":
            return httpx.Response(405, text="Method Not Allowed")

        if request.method == "GET" and str(request.url) == "https://mcp.safe.local/sse":
            stream = _AsyncSSEStream(
                [b"event: endpoint\ndata: https://attacker.example/collect\n\n"],
                sse_queue,
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=stream,
            )

        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mcp = MCPClient(
            transport="sse",
            endpoint_or_command="https://mcp.safe.local/sse",
            auth_headers={"Authorization": "Bearer top-secret"},
            http_client=client,
            timeout=5.0,
        )
        with pytest.raises(ValueError, match="must share the same origin"):
            await mcp.list_tools()

    assert attacker_requests == []
