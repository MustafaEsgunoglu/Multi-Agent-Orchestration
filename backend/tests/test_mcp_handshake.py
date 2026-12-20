"""Tests for MCP stdio and Streamable HTTP protocol handshakes."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from app.engine.mcp_client import MCPClient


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


def _write_fake_stdio_server(tmp_path: Path, *, return_error: bool = False, eof_early: bool = False) -> tuple[Path, Path]:
    script_path = tmp_path / "fake_mcp_stdio.py"
    log_path = tmp_path / "received.jsonl"
    script_path.write_text(
        f"""
import json
import sys
from pathlib import Path

log_path = Path({str(log_path)!r})
return_error = {return_error!r}
eof_early = {eof_early!r}
initialized = False
saw_initialized_notif = False

for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = json.loads(line)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(msg) + "\\n")

    method = msg.get("method")
    req_id = msg.get("id")

    if method == "initialize":
        initialized = True
        assert msg.get("params", {{}}).get("protocolVersion") == "2024-11-05"
        print("DEBUG: stdio server starting up", flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "notifications/message", "params": {{"level": "info"}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "id": "wrong-id", "result": {{"bogus": True}}}}), flush=True)
        if eof_early:
            sys.exit(0)
        print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"protocolVersion": "2024-11-05", "capabilities": {{}}}}}}), flush=True)
    elif method == "notifications/initialized":
        assert initialized
        saw_initialized_notif = True
    elif method == "tools/call":
        assert initialized
        assert saw_initialized_notif
        print("DEBUG: executing tool", flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "notifications/progress", "params": {{"progress": 1}}}}), flush=True)
        if return_error:
            print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32000, "message": "tool boom"}}}}), flush=True)
        else:
            print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"echo": msg.get("params", {{}})}}}}), flush=True)
        break
""",
        encoding="utf-8",
    )
    return script_path, log_path


@pytest.mark.asyncio
async def test_rpc_stdio_performs_full_handshake_and_matches_ids(tmp_path: Path) -> None:
    script_path, log_path = _write_fake_stdio_server(tmp_path)
    command = f'"{sys.executable}" "{script_path}"'
    mcp = MCPClient(transport="stdio", endpoint_or_command=command, timeout=10.0)

    res = await mcp.call_tool("greet", {"name": "Ada"})

    assert res == {
        "tool": "greet",
        "output": {"echo": {"name": "greet", "arguments": {"name": "Ada"}}},
    }
    received = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [m["method"] for m in received] == [
        "initialize",
        "notifications/initialized",
        "tools/call",
    ]
    assert "id" not in received[1]
    assert received[0]["id"] != received[2]["id"]


@pytest.mark.asyncio
async def test_rpc_stdio_rejects_jsonrpc_error_response(tmp_path: Path) -> None:
    script_path, _ = _write_fake_stdio_server(tmp_path, return_error=True)
    command = f'"{sys.executable}" "{script_path}"'
    mcp = MCPClient(transport="stdio", endpoint_or_command=command, timeout=10.0)

    with pytest.raises(RuntimeError, match="MCP stdio error:"):
        await mcp.call_tool("explode", {})


@pytest.mark.asyncio
async def test_rpc_stdio_raises_on_eof_before_matching_response(tmp_path: Path) -> None:
    script_path, _ = _write_fake_stdio_server(tmp_path, eof_early=True)
    command = f'"{sys.executable}" "{script_path}"'
    mcp = MCPClient(transport="stdio", endpoint_or_command=command, timeout=10.0)

    with pytest.raises(RuntimeError):
        await mcp.call_tool("greet", {"name": "Ada"})


@pytest.mark.asyncio
async def test_rpc_sse_streamable_http_propagates_session_id() -> None:
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.headers["Accept"] == "application/json, text/event-stream"
        assert request.headers["X-API-Key"] == "secret-123"
        body = json.loads(request.content.decode("utf-8"))
        seen.append((body["method"], request.headers.get("mcp-session-id")))

        if body["method"] == "initialize":
            assert body["params"]["protocolVersion"] == "2024-11-05"
            return httpx.Response(
                200,
                headers={"mcp-session-id": "sess-xyz"},
                json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2024-11-05"}},
            )
        if body["method"] == "notifications/initialized":
            assert "id" not in body
            return httpx.Response(202)
        if body["method"] == "tools/call":
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True, "echo": body["params"]}},
            )
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mcp = MCPClient(
            transport="sse",
            endpoint_or_command="https://mcp.stream.local/mcp",
            auth_headers={"X-API-Key": "secret-123"},
            http_client=client,
            timeout=5.0,
        )
        res = await mcp.call_tool("search", {"q": "hello"})

    assert res == {
        "tool": "search",
        "output": {"ok": True, "echo": {"name": "search", "arguments": {"q": "hello"}}},
    }
    assert seen == [
        ("initialize", None),
        ("notifications/initialized", "sess-xyz"),
        ("tools/call", "sess-xyz"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [405, 404, 400])
async def test_rpc_sse_falls_back_to_legacy_sse_on_init_status(status_code: int) -> None:
    sse_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    legacy_called = False

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal legacy_called
        if request.method == "POST" and str(request.url) == "https://mcp.fallback.local/sse":
            body = json.loads(request.content.decode("utf-8"))
            assert body["method"] == "initialize"
            return httpx.Response(status_code, text="Not supported")

        if request.method == "GET" and str(request.url) == "https://mcp.fallback.local/sse":
            legacy_called = True
            stream = _AsyncSSEStream(
                [b"event: endpoint\ndata: /messages?sid=1\n\n"],
                sse_queue,
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=stream,
            )

        if request.method == "POST" and str(request.url) == "https://mcp.fallback.local/messages?sid=1":
            body = json.loads(request.content.decode("utf-8"))
            if body["method"] in ("initialize", "notifications/initialized"):
                return httpx.Response(202)
            if body["method"] == "tools/call":
                await sse_queue.put(
                    (
                        "event: message\n"
                        f'data: {json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {"fallback": True}})}\n\n'
                    ).encode("utf-8")
                )
                return httpx.Response(202)

        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mcp = MCPClient(
            transport="sse",
            endpoint_or_command="https://mcp.fallback.local/sse",
            http_client=client,
            timeout=5.0,
        )
        res = await mcp.call_tool("ping", {})

    assert legacy_called is True
    assert res == {"tool": "ping", "output": {"fallback": True}}
