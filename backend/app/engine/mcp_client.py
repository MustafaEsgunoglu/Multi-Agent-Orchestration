"""Native MCP (SSE & stdio) client and dynamic OpenAPI/Swagger-to-Tool converter."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import shlex
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote, urljoin, urlsplit
from uuid import uuid4

import httpx

from app.core.config import get_settings

HTTP_METHODS = ("get", "post", "put", "patch", "delete")


@dataclass(frozen=True, slots=True)
class DynamicToolSpec:
    """Normalized tool definition produced from either an MCP server or an OpenAPI spec."""

    name: str
    description: str
    parameters_schema: dict[str, Any]
    source_kind: Literal["mcp", "openapi"]
    metadata: dict[str, Any] = field(default_factory=dict)


_DISALLOWED_STDIO_TOKENS = (";", "&&", "||", "|", "`", "$(")


def validate_stdio_command(command: str) -> list[str]:
    """Validate and parse a stdio MCP command against safety and tenant policy."""
    cleaned = command.strip()
    if not cleaned:
        raise ValueError("Empty stdio MCP command.")

    for token in _DISALLOWED_STDIO_TOKENS:
        if token in cleaned:
            raise ValueError(f"Disallowed shell token {token!r} in stdio MCP command.")

    if "\\" in cleaned or os.name == "nt":
        raw_args = shlex.split(cleaned, posix=False)
        args = [
            tok[1:-1] if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'") else tok
            for tok in raw_args
        ]
    else:
        args = shlex.split(cleaned)
    if not args or not args[0].strip():
        raise ValueError("Empty stdio MCP command.")

    settings = get_settings()
    if settings.app_env not in ("development", "test") and not settings.allow_stdio_mcp:
        raise ValueError("stdio MCP transport is disabled outside development/test.")

    if settings.allowed_stdio_commands:
        allowed = {cmd.strip().lower() for cmd in settings.allowed_stdio_commands if cmd.strip()}
        binary_name = args[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
        if binary_name not in allowed:
            raise ValueError(f"stdio MCP command binary {binary_name!r} is not in the allowlist.")

    return args


def validate_http_url(url: str) -> str:
    """Validate that a URL uses http:// or https:// with a non-empty host."""
    cleaned = url.strip()
    parts = urlsplit(cleaned)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"Unsupported or invalid URL: {url!r}")
    if get_settings().app_env not in ("development", "test"):
        hostname = (parts.hostname or "").lower()
        if hostname == "localhost" or hostname.endswith(".localhost"):
            raise ValueError("URL target host is not allowed outside development/test.")
        try:
            ip = ipaddress.ip_address(hostname)
        except ValueError:
            pass
        else:
            if (
                ip.is_loopback
                or ip.is_private
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_reserved
                or ip.is_unspecified
            ):
                raise ValueError("URL target host is not allowed outside development/test.")
    return cleaned


async def fetch_openapi_spec(
    spec_url: str,
    *,
    auth_headers: dict[str, str] | None = None,
    http_client: httpx.AsyncClient | None = None,
    timeout: float = 15.0,
) -> tuple[dict[str, Any], str]:
    """Fetch an OpenAPI 3.x / Swagger 2.x JSON document and derive its base URL."""
    validated_url = validate_http_url(spec_url)
    parts = urlsplit(validated_url)
    headers = dict(auth_headers or {})

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=timeout)
    try:
        response = await client.get(validated_url, headers=headers)
        response.raise_for_status()
        spec = response.json()
    finally:
        if owns_client:
            await client.aclose()

    if not isinstance(spec, dict):
        raise ValueError("OpenAPI specification response must be a JSON object.")

    servers = spec.get("servers")
    if isinstance(servers, list) and servers and isinstance(servers[0], dict) and servers[0].get("url"):
        raw_server = str(servers[0]["url"]).strip()
        if raw_server.startswith(("http://", "https://")):
            resolved_base_url = raw_server.rstrip("/")
        else:
            origin = f"{parts.scheme}://{parts.netloc}/"
            resolved_base_url = urljoin(origin, raw_server.lstrip("/")).rstrip("/")
    elif spec.get("host"):
        schemes = spec.get("schemes") or ["https"]
        base_path = spec.get("basePath", "")
        resolved_base_url = f"{schemes[0]}://{spec['host']}{base_path}".rstrip("/")
    else:
        resolved_base_url = f"{parts.scheme}://{parts.netloc}"

    resolved_base_url = validate_http_url(resolved_base_url)
    return spec, resolved_base_url


def dynamic_tool_to_openai_schema(tool: DynamicToolSpec) -> dict[str, Any]:
    """Convert a DynamicToolSpec into an OpenAI-compatible function tool schema."""
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters_schema,
        },
    }


def parse_openapi_spec(
    spec: dict[str, Any],
    *,
    base_url: str | None = None,
) -> list[DynamicToolSpec]:
    """Convert an OpenAPI 3.x / Swagger 2.x JSON schema into callable DynamicToolSpecs."""
    resolved_base = base_url
    if not resolved_base:
        servers = spec.get("servers") or []
        if servers and isinstance(servers[0], dict):
            resolved_base = str(servers[0].get("url", "")).rstrip("/")
        elif spec.get("host"):
            schemes = spec.get("schemes") or ["https"]
            base_path = spec.get("basePath", "")
            resolved_base = f"{schemes[0]}://{spec['host']}{base_path}".rstrip("/")
        else:
            resolved_base = ""

    tools: list[DynamicToolSpec] = []
    paths = spec.get("paths") or {}

    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        for method in HTTP_METHODS:
            operation = path_item.get(method)
            if not isinstance(operation, dict):
                continue

            op_id = operation.get("operationId") or f"{method}_{path.strip('/').replace('/', '_')}"
            op_name = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in str(op_id))
            description = str(
                operation.get("summary") or operation.get("description") or f"{method.upper()} {path}"
            )

            properties: dict[str, Any] = {}
            required: list[str] = []
            path_params: list[str] = []
            query_params: list[str] = []

            has_json_body = False
            for param in operation.get("parameters") or []:
                if not isinstance(param, dict) or not param.get("name"):
                    continue
                p_name = str(param["name"])
                p_in = str(param.get("in", "query"))
                p_schema = param.get("schema") or {"type": "string"}
                if p_in == "body":
                    has_json_body = True
                    properties["body"] = {
                        **p_schema,
                        "description": str(param.get("description", "")),
                    }
                    if param.get("required"):
                        required.append("body")
                    continue
                properties[p_name] = {
                    **p_schema,
                    "description": str(param.get("description", "")),
                }
                if param.get("required"):
                    required.append(p_name)
                if p_in == "path":
                    path_params.append(p_name)
                elif p_in == "query":
                    query_params.append(p_name)

            request_body = operation.get("requestBody")
            if isinstance(request_body, dict):
                json_content = (request_body.get("content") or {}).get("application/json")
                if isinstance(json_content, dict) and isinstance(json_content.get("schema"), dict):
                    has_json_body = True
                    properties["body"] = json_content["schema"]
                    if request_body.get("required"):
                        required.append("body")

            tools.append(
                DynamicToolSpec(
                    name=op_name,
                    description=description,
                    parameters_schema={
                        "type": "object",
                        "properties": properties,
                        "required": required,
                    },
                    source_kind="openapi",
                    metadata={
                        "method": method.upper(),
                        "path": path,
                        "base_url": resolved_base,
                        "path_params": path_params,
                        "query_params": query_params,
                        "has_json_body": has_json_body,
                    },
                )
            )

    return tools


async def invoke_openapi_tool(
    tool: DynamicToolSpec,
    arguments: dict[str, Any],
    *,
    auth_headers: dict[str, str] | None = None,
    http_client: httpx.AsyncClient | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Execute a converted OpenAPI tool with path/query/body mapping."""
    if tool.source_kind != "openapi":
        raise ValueError("invoke_openapi_tool requires an OpenAPI DynamicToolSpec.")

    meta = tool.metadata
    path = str(meta["path"])
    for p_name in meta.get("path_params", []):
        if p_name not in arguments:
            raise ValueError(f"Missing required path parameter '{p_name}'.")
        path = path.replace(f"{{{p_name}}}", quote(str(arguments[p_name]), safe=""))

    base_url = str(meta.get("base_url", "")).rstrip("/")
    url = validate_http_url(f"{base_url}{path}")
    query = {k: arguments[k] for k in meta.get("query_params", []) if k in arguments}
    json_body = arguments.get("body") if meta.get("has_json_body") else None
    headers = dict(auth_headers or {})

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=timeout)
    try:
        response = await client.request(
            method=str(meta["method"]),
            url=url,
            params=query or None,
            json=json_body,
            headers=headers,
        )
        content_type = response.headers.get("content-type", "")
        body: Any = (
            response.json()
            if "application/json" in content_type.lower() and response.content
            else response.text
        )
        return {
            "status_code": response.status_code,
            "ok": response.is_success,
            "output": body,
        }
    finally:
        if owns_client:
            await client.aclose()


class MCPClient:
    """Lightweight Model Context Protocol JSON-RPC 2.0 client (SSE/HTTP and stdio)."""

    def __init__(
        self,
        *,
        transport: Literal["sse", "stdio"],
        endpoint_or_command: str,
        auth_headers: dict[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.transport = transport
        self.endpoint_or_command = endpoint_or_command
        self._auth_headers = dict(auth_headers or {})
        self._http_client = http_client
        self._timeout = timeout

    async def _rpc_sse(self, method: str, params: dict[str, Any] | None = None) -> Any:
        validate_http_url(self.endpoint_or_command)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._auth_headers,
        }
        init_payload = {
            "jsonrpc": "2.0",
            "id": uuid4().hex,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "orchestrator", "version": "1.0"},
            },
        }
        notif_payload = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        }
        target_payload = {
            "jsonrpc": "2.0",
            "id": uuid4().hex,
            "method": method,
            "params": params or {},
        }
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=self._timeout)
        should_fallback = False
        try:
            init_resp = await client.post(
                self.endpoint_or_command,
                json=init_payload,
                headers=headers,
            )
            if init_resp.status_code in (405, 404, 400):
                should_fallback = True
            else:
                init_resp.raise_for_status()
                init_data = self._parse_json_or_sse_response(
                    init_resp, expected_id=init_payload.get("id")
                )
                if "error" in init_data and init_data["error"] is not None:
                    raise RuntimeError(f"MCP error: {init_data['error']}")
                session_id = init_resp.headers.get("mcp-session-id")
                session_headers = {
                    **headers,
                    **({"Mcp-Session-Id": session_id} if session_id else {}),
                }

                notif_resp = await client.post(
                    self.endpoint_or_command,
                    json=notif_payload,
                    headers=session_headers,
                )
                if notif_resp.status_code not in (200, 202, 204):
                    notif_resp.raise_for_status()

                response = await client.post(
                    self.endpoint_or_command,
                    json=target_payload,
                    headers=session_headers,
                )
                response.raise_for_status()
                data = self._parse_json_or_sse_response(
                    response, expected_id=target_payload.get("id")
                )
                if "error" in data and data["error"] is not None:
                    raise RuntimeError(f"MCP error: {data['error']}")
                return data.get("result", {})
        finally:
            if owns_client:
                await client.aclose()

        if should_fallback:
            return await self._rpc_legacy_sse(method, params)
        return {}

    async def _rpc_legacy_sse(self, method: str, params: dict[str, Any] | None = None) -> Any:
        validate_http_url(self.endpoint_or_command)
        sse_headers = {
            "Accept": "text/event-stream",
            **self._auth_headers,
        }
        post_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._auth_headers,
        }
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=self._timeout)
        try:
            async with client.stream(
                "GET",
                self.endpoint_or_command,
                headers=sse_headers,
            ) as response:
                response.raise_for_status()
                line_iter = response.aiter_lines()
                current_event: str | None = None

                async def _read_endpoint() -> str:
                    nonlocal current_event
                    async for raw_line in line_iter:
                        line = raw_line.strip()
                        if not line:
                            current_event = None
                            continue
                        if line.startswith("event:"):
                            current_event = line[len("event:") :].strip()
                            continue
                        if line.startswith("data:"):
                            data_str = line[len("data:") :].strip()
                            if not data_str:
                                continue
                            if current_event == "endpoint":
                                return data_str
                            try:
                                json.loads(data_str)
                            except ValueError:
                                return data_str
                    raise RuntimeError("MCP SSE stream closed before receiving endpoint event.")

                raw_endpoint = await asyncio.wait_for(_read_endpoint(), timeout=self._timeout)
                messages_url = validate_http_url(urljoin(self.endpoint_or_command, raw_endpoint))
                base_parts = urlsplit(self.endpoint_or_command)
                msg_parts = urlsplit(messages_url)
                if (msg_parts.scheme.lower(), msg_parts.netloc.lower()) != (
                    base_parts.scheme.lower(),
                    base_parts.netloc.lower(),
                ):
                    raise ValueError("MCP SSE endpoint URL must share the same origin.")

                init_payload = {
                    "jsonrpc": "2.0",
                    "id": uuid4().hex,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "orchestrator", "version": "1.0"},
                    },
                }
                init_resp = await client.post(messages_url, json=init_payload, headers=post_headers)
                if init_resp.status_code not in (200, 202):
                    init_resp.raise_for_status()

                notif_payload = {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                    "params": {},
                }
                notif_resp = await client.post(messages_url, json=notif_payload, headers=post_headers)
                if notif_resp.status_code not in (200, 202, 204):
                    notif_resp.raise_for_status()

                req_id = uuid4().hex
                target_payload = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": method,
                    "params": params or {},
                }
                target_resp = await client.post(messages_url, json=target_payload, headers=post_headers)
                if target_resp.status_code not in (200, 202):
                    target_resp.raise_for_status()

                if target_resp.status_code == 200 and target_resp.content:
                    try:
                        data = self._parse_json_or_sse_response(target_resp, expected_id=req_id)
                    except ValueError:
                        data = None
                    if isinstance(data, dict) and (
                        str(data.get("id")) == str(req_id) or "result" in data or "error" in data
                    ):
                        if "error" in data and data["error"] is not None:
                            raise RuntimeError(f"MCP error: {data['error']}")
                        return data.get("result", {})

                async def _wait_for_result() -> Any:
                    async for raw_line in line_iter:
                        line = raw_line.strip()
                        if not line.startswith("data:"):
                            continue
                        data_str = line[len("data:") :].strip()
                        if not data_str:
                            continue
                        try:
                            parsed = json.loads(data_str)
                        except ValueError:
                            continue
                        if isinstance(parsed, dict) and str(parsed.get("id")) == str(req_id):
                            if "error" in parsed and parsed["error"] is not None:
                                raise RuntimeError(f"MCP error: {parsed['error']}")
                            return parsed.get("result", {})
                    raise RuntimeError("MCP SSE stream closed before receiving RPC response.")

                return await asyncio.wait_for(_wait_for_result(), timeout=self._timeout)
        finally:
            if owns_client:
                await client.aclose()

    @staticmethod
    def _parse_json_or_sse_response(
        response: httpx.Response,
        expected_id: Any = None,
    ) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type.lower():
            last_payload: dict[str, Any] | None = None
            for line in response.text.splitlines():
                if line.startswith("data:"):
                    raw = line[len("data:") :].strip()
                    if not raw:
                        continue
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(parsed, dict):
                        last_payload = parsed
                        if expected_id is not None and str(parsed.get("id")) == str(expected_id):
                            return parsed
            return last_payload if last_payload is not None else {}
        return response.json()

    async def _rpc_stdio(self, method: str, params: dict[str, Any] | None = None) -> Any:
        args = validate_stdio_command(self.endpoint_or_command)

        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdin is not None and proc.stdout is not None
        stdin = proc.stdin
        stdout = proc.stdout

        async def _write_message(payload: dict[str, Any]) -> None:
            stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
            await stdin.drain()

        async def _read_response(expected_id: str) -> Any:
            while True:
                raw_line = await stdout.readline()
                if not raw_line:
                    raise RuntimeError(
                        "MCP stdio stream closed before receiving RPC response."
                    )
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(parsed, dict) or parsed.get("id") != expected_id:
                    continue
                if "error" in parsed and parsed["error"] is not None:
                    raise RuntimeError(f"MCP stdio error: {parsed['error']}")
                return parsed.get("result", {})

        async def _run_session() -> Any:
            init_id = uuid4().hex
            await _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": init_id,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "orchestrator", "version": "1.0"},
                    },
                }
            )
            await _read_response(init_id)

            await _write_message(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                    "params": {},
                }
            )

            req_id = uuid4().hex
            await _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": method,
                    "params": params or {},
                }
            )
            return await _read_response(req_id)

        try:
            return await asyncio.wait_for(_run_session(), timeout=self._timeout)
        finally:
            if not stdin.is_closing():
                stdin.close()
                try:
                    await stdin.wait_closed()
                except Exception:
                    pass
            if proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()

    async def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        if self.transport == "sse":
            return await self._rpc_sse(method, params)
        if self.transport == "stdio":
            return await self._rpc_stdio(method, params)
        raise ValueError(f"Unsupported MCP transport: {self.transport}")

    async def list_tools(self) -> list[DynamicToolSpec]:
        result = await self._rpc("tools/list")
        raw_tools = result.get("tools", []) if isinstance(result, dict) else []
        return [
            DynamicToolSpec(
                name=str(t["name"]),
                description=str(t.get("description", "")),
                parameters_schema=dict(t.get("inputSchema") or {"type": "object", "properties": {}}),
                source_kind="mcp",
                metadata={"transport": self.transport, "endpoint": self.endpoint_or_command},
            )
            for t in raw_tools
            if isinstance(t, dict) and t.get("name")
        ]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self._rpc("tools/call", {"name": name, "arguments": arguments})
        return {"tool": name, "output": result}
