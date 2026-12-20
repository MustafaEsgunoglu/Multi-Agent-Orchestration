"""Centralized multi-tenant runtime for ToolNode and AgentNode tool execution."""

from __future__ import annotations

import base64
import json
import re
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_secret
from app.db.models import McpServer
from app.engine.llm import ImageClient, LiteLLMClient
from app.engine.mcp_client import (
    DynamicToolSpec,
    MCPClient,
    fetch_openapi_spec,
    invoke_openapi_tool,
    parse_openapi_spec,
    validate_http_url,
)

if TYPE_CHECKING:
    from app.engine.nodes import ApiKeyResolver, RagRetriever, ToolExecutor
    from app.engine.state import WorkflowState
    from app.rag.retriever import RetrievedChunk
    from app.schemas.workflow import ToolNode

_TEMPLATE_TOKEN_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")


def _extract_initial_prompt(payload: dict[str, Any]) -> str:
    for key in ("prompt", "message", "query", "input", "text"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return str(payload) if payload else ""


def _format_rag_context(hits: list[RetrievedChunk]) -> str:
    return "\n\n---\n\n".join(
        f"[Source: {hit.filename} (chunk {hit.chunk_index})]\n{hit.content}"
        for hit in hits
    )


def _resolve_template_value(value: Any, state: WorkflowState) -> Any:
    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            token = match.group(1)
            if token == "last_output":
                return str(state.get("last_output", ""))
            if token.startswith("input."):
                key = token[len("input.") :]
                input_data = state.get("input")
                if isinstance(input_data, dict):
                    return str(input_data.get(key, ""))
                return ""
            if token.startswith("context."):
                key = token[len("context.") :]
                context_data = state.get("context")
                if isinstance(context_data, dict):
                    return str(context_data.get(key, ""))
                return ""
            return match.group(0)

        return _TEMPLATE_TOKEN_RE.sub(_replace, value)

    if isinstance(value, dict):
        return {k: _resolve_template_value(v, state) for k, v in value.items()}

    if isinstance(value, list):
        return [_resolve_template_value(item, state) for item in value]

    return value


def resolve_template_params(params: dict[str, Any], state: WorkflowState) -> dict[str, Any]:
    """Recursively resolve `{{last_output}}`, `{{input.<key>}}`, and `{{context.<key>}}` placeholders."""
    return cast(dict[str, Any], _resolve_template_value(params, state))


async def _load_active_mcp_server(
    db: AsyncSession,
    tenant_id: UUID,
    workspace_id: UUID,
    server_id: UUID,
) -> McpServer:
    """Load an active McpServer strictly scoped to tenant_id and workspace_id."""
    stmt = select(McpServer).where(
        McpServer.id == server_id,
        McpServer.tenant_id == tenant_id,
        McpServer.workspace_id == workspace_id,
        McpServer.is_active.is_(True),
    )
    result = await db.execute(stmt)
    server = result.scalar_one_or_none()
    if server is None:
        raise ValueError(f"Active MCP server '{server_id}' not found in workspace.")
    return server


def _decrypt_auth_headers(server: McpServer, tenant_id: UUID) -> dict[str, str] | None:
    """Decrypt MCP server auth headers in memory immediately before execution."""
    if not server.encrypted_auth_headers:
        return None
    raw = decrypt_secret(server.encrypted_auth_headers, aad=str(tenant_id))
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError("Invalid encrypted MCP auth headers payload.") from None
    if not isinstance(data, dict):
        raise ValueError("Invalid encrypted MCP auth headers payload.")
    return {str(k): str(v) for k, v in data.items()}


async def _resolve_tool_auth_headers(
    node: ToolNode,
    api_key_resolver: ApiKeyResolver | None,
) -> dict[str, str]:
    """Decrypt a ToolNode's referenced API key into an outgoing auth header."""
    if (
        node.data.auth_api_key_id is None
        or node.data.auth_scheme == "none"
        or api_key_resolver is None
    ):
        return {}
    secret = await api_key_resolver(node.data.auth_api_key_id)
    if not secret:
        return {}
    if node.data.auth_scheme == "bearer":
        return {node.data.auth_header_name: f"Bearer {secret}"}
    if node.data.auth_scheme == "raw":
        return {node.data.auth_header_name: secret}
    return {}


def _find_latest_image_source(state: WorkflowState) -> dict[str, Any] | None:
    """Return the latest image artifact, falling back to the latest image attachment."""
    for source_list in (state.get("artifacts", []), state.get("attachments", [])):
        if not isinstance(source_list, list):
            continue
        for item in reversed(source_list):
            if (
                isinstance(item, dict)
                and item.get("kind") == "image"
                and isinstance(item.get("data_url"), str)
                and item["data_url"].startswith("data:")
            ):
                return item
    return None


def _decode_data_url(data_url: str) -> tuple[str, bytes]:
    """Parse a base64 data URL into (mime_type, raw_bytes)."""
    header, sep, b64_payload = data_url.partition(",")
    if not sep or ";base64" not in header:
        raise ValueError("Image data URL must be base64-encoded.")
    mime_part = header[len("data:") :].split(";", 1)[0].strip()
    mime_type = mime_part or "image/png"
    raw_bytes = base64.b64decode(b64_payload)
    return mime_type, raw_bytes


def build_tool_executor(
    db: AsyncSession | None,
    tenant_id: UUID,
    workspace_id: UUID,
    *,
    api_key_resolver: ApiKeyResolver | None = None,
    rag_retriever: RagRetriever | None = None,
    http_client: httpx.AsyncClient | None = None,
    image_client: ImageClient | None = None,
) -> ToolExecutor:
    """Build a run-scoped ToolExecutor supporting rag, mcp, openapi, http, and image ToolNodes."""
    openapi_cache: dict[str, tuple[list[DynamicToolSpec], str]] = {}

    async def execute_tool(node: ToolNode, state: WorkflowState) -> dict[str, Any]:
        tool_kind = node.data.tool_kind

        if tool_kind == "rag":
            if rag_retriever is None:
                return {"tool_kind": "rag", "status": "no_retriever_bound", "output": ""}
            query = str(
                node.data.static_params.get("query")
                or state.get("last_output", "")
                or _extract_initial_prompt(state.get("input", {}))
            ).strip()
            hits = (
                await rag_retriever(
                    query,
                    node.data.rag_top_k,
                    list(node.data.rag_collection_ids),
                )
                if query
                else []
            )
            formatted = (
                _format_rag_context(hits)
                if hits
                else "No matching documents found in authorized collections."
            )
            return {
                "tool_kind": "rag",
                "chunk_count": len(hits),
                "chunks": [
                    {
                        "document_id": str(h.document_id),
                        "collection_id": str(h.collection_id) if h.collection_id else None,
                        "filename": h.filename,
                        "chunk_index": h.chunk_index,
                        "content": h.content,
                        "score": h.score,
                    }
                    for h in hits
                ],
                "output": formatted,
            }

        if tool_kind == "mcp":
            if db is None:
                raise ValueError("MCP tool execution requires a database session.")
            if node.data.mcp_server_id is None:
                raise ValueError("ToolNode 'mcp' requires mcp_server_id.")
            if not node.data.operation_name:
                raise ValueError("ToolNode 'mcp' requires operation_name.")

            server = await _load_active_mcp_server(
                db,
                tenant_id,
                workspace_id,
                node.data.mcp_server_id,
            )
            headers = _decrypt_auth_headers(server, tenant_id)
            resolved_args = resolve_template_params(dict(node.data.static_params or {}), state)
            client = MCPClient(
                transport=cast(Any, server.transport),
                endpoint_or_command=server.endpoint_or_command,
                auth_headers=headers,
                http_client=http_client,
            )
            result = await client.call_tool(node.data.operation_name, resolved_args)
            return {
                "tool_kind": "mcp",
                "server_id": str(server.id),
                "operation": node.data.operation_name,
                **result,
            }

        if tool_kind == "openapi":
            if not node.data.openapi_spec_url:
                raise ValueError("ToolNode 'openapi' requires openapi_spec_url.")
            if not node.data.operation_name:
                raise ValueError("ToolNode 'openapi' requires operation_name.")

            spec_url = node.data.openapi_spec_url
            auth_headers = await _resolve_tool_auth_headers(node, api_key_resolver)
            cached = openapi_cache.get(spec_url)
            if cached is None:
                spec, base_url = await fetch_openapi_spec(
                    spec_url,
                    auth_headers=auth_headers,
                    http_client=http_client,
                )
                tools = parse_openapi_spec(spec, base_url=base_url)
                openapi_cache[spec_url] = (tools, base_url)
            else:
                tools, _base_url = cached

            tool = next((t for t in tools if t.name == node.data.operation_name), None)
            if tool is None:
                raise ValueError(f"OpenAPI operation '{node.data.operation_name}' not found.")

            resolved_args = resolve_template_params(dict(node.data.static_params or {}), state)
            res = await invoke_openapi_tool(
                tool,
                resolved_args,
                auth_headers=auth_headers,
                http_client=http_client,
            )
            return {
                "tool_kind": "openapi",
                "operation": node.data.operation_name,
                **res,
            }

        if tool_kind == "http":
            params = resolve_template_params(dict(node.data.static_params or {}), state)
            url = validate_http_url(str(params.get("url", "")))
            method = str(params.get("method", "GET")).upper()
            query_params = params.get("params") if isinstance(params.get("params"), dict) else None
            headers = (
                {str(k): str(v) for k, v in params["headers"].items()}
                if isinstance(params.get("headers"), dict)
                else {}
            )
            auth_headers = await _resolve_tool_auth_headers(node, api_key_resolver)
            if auth_headers:
                auth_keys_lower = {k.lower() for k in auth_headers}
                headers = {
                    k: v for k, v in headers.items() if k.lower() not in auth_keys_lower
                }
                headers.update(auth_headers)
            json_body = params.get("body") if "body" in params else None

            owns_client = http_client is None
            client = http_client or httpx.AsyncClient(timeout=30.0)
            try:
                response = await client.request(
                    method=method,
                    url=url,
                    params=query_params,
                    headers=headers,
                    json=json_body,
                )
                content_type = response.headers.get("content-type", "")
                body: Any = (
                    response.json()
                    if "application/json" in content_type.lower() and response.content
                    else response.text
                )
                return {
                    "tool_kind": "http",
                    "status_code": response.status_code,
                    "ok": response.is_success,
                    "output": body,
                }
            finally:
                if owns_client:
                    await client.aclose()

        if tool_kind == "image":
            api_key = (
                await api_key_resolver(node.data.auth_api_key_id)
                if node.data.auth_api_key_id is not None and api_key_resolver is not None
                else None
            )
            params = resolve_template_params(dict(node.data.static_params or {}), state)
            prompt = str(
                params.get("prompt")
                or state.get("last_output")
                or _extract_initial_prompt(state.get("input", {}))
            ).strip()
            if not prompt:
                raise ValueError("Image tool requires a non-empty prompt.")
            model = str(params.get("model") or "gpt-image-1")
            size = str(params.get("size") or "1024x1024")
            operation = (node.data.operation_name or "generate").strip().lower()
            if operation not in ("generate", "edit"):
                raise ValueError(
                    f"Unsupported image operation '{operation}'. Expected 'generate' or 'edit'."
                )
            client = image_client or LiteLLMClient()

            if operation == "edit":
                source = _find_latest_image_source(state)
                if source is None:
                    raise ValueError(
                        "Image edit requires an attached or previously generated image."
                    )
                src_mime, image_bytes = _decode_data_url(str(source["data_url"]))
                src_filename = str(source.get("filename") or "input.png")
                img_res = await client.aimage_edit(
                    model=model,
                    prompt=prompt,
                    image_bytes=image_bytes,
                    filename=src_filename,
                    content_type=src_mime,
                    api_key=api_key,
                    size=size,
                )
            else:
                img_res = await client.aimage_generate(
                    model=model,
                    prompt=prompt,
                    api_key=api_key,
                    size=size,
                )

            artifact = {
                "id": str(uuid4()),
                "kind": "image",
                "filename": f"{node.id}_{operation}.png",
                "content_type": img_res.content_type,
                "data_url": img_res.data_url,
                "model": img_res.model,
                "prompt": prompt,
            }
            action_label = "Edited image" if operation == "edit" else "Generated image"
            return {
                "tool_kind": "image",
                "operation": operation,
                "model": img_res.model,
                "output": f"{action_label} ({artifact['filename']}) using {img_res.model}.",
                "artifacts": [artifact],
            }

        raise ValueError(f"Unsupported tool_kind: {tool_kind}")

    return execute_tool


class DefaultAgentToolProvider:
    """Run-scoped tenant-isolated MCP tool discovery and invocation provider for AgentNodes."""

    def __init__(
        self,
        db: AsyncSession,
        tenant_id: UUID,
        workspace_id: UUID,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._db = db
        self._tenant_id = tenant_id
        self._workspace_id = workspace_id
        self._http_client = http_client
        self._server_tools_cache: dict[UUID, list[DynamicToolSpec]] = {}
        self._tool_binding_cache: dict[str, McpServer] = {}

    async def list_tools(
        self,
        mcp_server_ids: list[UUID],
        allowed_tool_names: list[str] | None = None,
    ) -> list[DynamicToolSpec]:
        """Discover and cache MCP tools across deduplicated active servers."""
        unique_ids = list(dict.fromkeys(mcp_server_ids))
        collected: list[DynamicToolSpec] = []

        for server_id in unique_ids:
            if server_id not in self._server_tools_cache:
                server = await _load_active_mcp_server(
                    self._db,
                    self._tenant_id,
                    self._workspace_id,
                    server_id,
                )
                headers = _decrypt_auth_headers(server, self._tenant_id)
                client = MCPClient(
                    transport=cast(Any, server.transport),
                    endpoint_or_command=server.endpoint_or_command,
                    auth_headers=headers,
                    http_client=self._http_client,
                )
                tools = await client.list_tools()
                self._server_tools_cache[server_id] = tools
                for tool in tools:
                    self._tool_binding_cache[tool.name] = server

            collected.extend(self._server_tools_cache[server_id])

        if allowed_tool_names:
            allowed = set(allowed_tool_names)
            return [t for t in collected if t.name in allowed]

        return collected

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Invoke a discovered MCP tool on its bound active server with freshly decrypted headers."""
        server = self._tool_binding_cache.get(tool_name)
        if server is None:
            raise ValueError(f"Tool '{tool_name}' is not bound to any active MCP server.")

        headers = _decrypt_auth_headers(server, self._tenant_id)
        client = MCPClient(
            transport=cast(Any, server.transport),
            endpoint_or_command=server.endpoint_or_command,
            auth_headers=headers,
            http_client=self._http_client,
        )
        return await client.call_tool(tool_name, arguments)


def build_agent_tool_provider(
    db: AsyncSession,
    tenant_id: UUID,
    workspace_id: UUID,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> DefaultAgentToolProvider:
    """Factory creating a run-scoped DefaultAgentToolProvider."""
    return DefaultAgentToolProvider(
        db,
        tenant_id,
        workspace_id,
        http_client=http_client,
    )
