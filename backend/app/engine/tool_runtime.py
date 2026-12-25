"""Centralized multi-tenant runtime for ToolNode and AgentNode tool execution."""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
import re
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote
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
    from app.schemas.workflow import (
        AgentHttpToolSpec,
        AgentOpenApiToolBinding,
        ToolNode,
    )

OAuthTokenResolver = Callable[[UUID], Awaitable[str]]

_TEMPLATE_TOKEN_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")
_PATH_PARAM_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_MAX_TOOL_NAME_LEN = 64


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


async def _resolve_mcp_auth_headers(
    server: McpServer,
    tenant_id: UUID,
    oauth_token_resolver: OAuthTokenResolver | None,
) -> dict[str, str] | None:
    """Decrypt MCP auth headers and merge an OAuth2 Bearer token if configured."""
    headers = dict(_decrypt_auth_headers(server, tenant_id) or {})
    oauth_connection_id = getattr(server, "oauth_connection_id", None)
    if oauth_connection_id is not None:
        if oauth_token_resolver is None:
            raise ValueError("OAuth2 connection requires an oauth_token_resolver.")
        token = await oauth_token_resolver(oauth_connection_id)
        if token:
            headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
            headers["Authorization"] = f"Bearer {token}"
    return headers or None


async def _resolve_auth_headers(
    *,
    auth_api_key_id: UUID | None,
    auth_header_name: str,
    auth_scheme: str,
    api_key_resolver: ApiKeyResolver | None,
    oauth_connection_id: UUID | None = None,
    oauth_token_resolver: OAuthTokenResolver | None = None,
) -> tuple[dict[str, str], str | None]:
    """Resolve an OAuth2 connection token or API key into an outgoing auth header.

    Returns `(headers, raw_secret)` so callers can redact echoed secrets on errors.
    """
    if oauth_connection_id is not None:
        if oauth_token_resolver is None:
            raise ValueError("OAuth2 connection requires an oauth_token_resolver.")
        token = await oauth_token_resolver(oauth_connection_id)
        if not token:
            return {}, None
        if auth_scheme == "raw":
            return {auth_header_name: token}, token
        return {auth_header_name: f"Bearer {token}"}, token

    if auth_api_key_id is None or auth_scheme == "none" or api_key_resolver is None:
        return {}, None
    secret = await api_key_resolver(auth_api_key_id)
    if not secret:
        return {}, None
    if auth_scheme == "bearer":
        return {auth_header_name: f"Bearer {secret}"}, secret
    if auth_scheme == "raw":
        return {auth_header_name: secret}, secret
    return {}, None


async def _resolve_tool_auth_headers(
    node: ToolNode,
    api_key_resolver: ApiKeyResolver | None,
    oauth_token_resolver: OAuthTokenResolver | None = None,
) -> tuple[dict[str, str], str | None]:
    """Resolve a ToolNode's OAuth2 connection or API key into an outgoing auth header."""
    return await _resolve_auth_headers(
        auth_api_key_id=node.data.auth_api_key_id,
        auth_header_name=node.data.auth_header_name,
        auth_scheme=node.data.auth_scheme,
        api_key_resolver=api_key_resolver,
        oauth_connection_id=node.data.oauth_connection_id,
        oauth_token_resolver=oauth_token_resolver,
    )


def _secret_variants(secret: str | None) -> list[str]:
    if not secret:
        return []
    return [f"Bearer {secret}", secret]


def _redact_secret(text: str, secret: str | None) -> str:
    return _redact_secrets_in_text(text, _secret_variants(secret))


def _extract_header_secrets(headers: dict[str, str] | None) -> list[str]:
    """Extract secret header values (including bare tokens after 'Bearer ')."""
    if not headers:
        return []
    secrets: list[str] = []
    for val in headers.values():
        if not val:
            continue
        secrets.append(val)
        if val.lower().startswith("bearer "):
            bare = val[7:].strip()
            if bare:
                secrets.append(bare)
    return sorted(set(secrets), key=len, reverse=True)


def _redact_secrets_in_text(text: str, secrets: list[str]) -> str:
    redacted = text
    for secret in secrets:
        if secret and secret in redacted:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def _redact_value(value: Any, secret: str | None) -> Any:
    variants = _secret_variants(secret)
    if not variants:
        return value
    if isinstance(value, str):
        return _redact_secrets_in_text(value, variants)
    if isinstance(value, dict):
        return {k: _redact_value(v, secret) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(item, secret) for item in value]
    return value


def _disambiguate_tool_name(
    raw_name: str,
    taken: set[str],
    max_len: int = _MAX_TOOL_NAME_LEN,
) -> str:
    base = raw_name[:max_len]
    if base not in taken:
        return base
    idx = 2
    while True:
        suffix = f"__{idx}"
        candidate = f"{raw_name[: max_len - len(suffix)]}{suffix}"
        if candidate not in taken:
            return candidate
        idx += 1


@dataclass(frozen=True, slots=True)
class _McpToolBinding:
    server: McpServer
    remote_name: str


@dataclass(frozen=True, slots=True)
class _OpenApiToolBinding:
    spec_tool: DynamicToolSpec
    binding: AgentOpenApiToolBinding


@dataclass(frozen=True, slots=True)
class _HttpToolBinding:
    spec: AgentHttpToolSpec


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
    oauth_token_resolver: OAuthTokenResolver | None = None,
    rag_retriever: RagRetriever | None = None,
    http_client: httpx.AsyncClient | None = None,
    image_client: ImageClient | None = None,
) -> ToolExecutor:
    """Build a run-scoped ToolExecutor supporting rag, mcp, openapi, http, and image ToolNodes."""
    openapi_cache: dict[
        tuple[str, UUID | None, UUID | None, str, str],
        tuple[list[DynamicToolSpec], str],
    ] = {}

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
            headers = await _resolve_mcp_auth_headers(server, tenant_id, oauth_token_resolver)
            header_secrets = _extract_header_secrets(headers)
            resolved_args = resolve_template_params(dict(node.data.static_params or {}), state)
            client = MCPClient(
                transport=cast(Any, server.transport),
                endpoint_or_command=server.endpoint_or_command,
                auth_headers=headers,
                http_client=http_client,
            )
            try:
                result = await client.call_tool(node.data.operation_name, resolved_args)
            except Exception as exc:
                msg = str(exc)
                redacted = _redact_secrets_in_text(msg, header_secrets)
                if redacted != msg:
                    raise RuntimeError(redacted) from None
                raise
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
            auth_headers, raw_secret = await _resolve_tool_auth_headers(
                node,
                api_key_resolver,
                oauth_token_resolver,
            )
            cache_key = (
                spec_url,
                node.data.auth_api_key_id,
                node.data.oauth_connection_id,
                node.data.auth_header_name,
                node.data.auth_scheme,
            )
            cached = openapi_cache.get(cache_key)
            if cached is None:
                try:
                    spec, base_url = await fetch_openapi_spec(
                        spec_url,
                        auth_headers=auth_headers,
                        http_client=http_client,
                    )
                except Exception as exc:
                    if raw_secret and raw_secret in str(exc):
                        raise RuntimeError(_redact_secret(str(exc), raw_secret)) from None
                    raise
                tools = parse_openapi_spec(spec, base_url=base_url)
                openapi_cache[cache_key] = (tools, base_url)
            else:
                tools, _base_url = cached

            tool = next((t for t in tools if t.name == node.data.operation_name), None)
            if tool is None:
                raise ValueError(f"OpenAPI operation '{node.data.operation_name}' not found.")

            resolved_args = resolve_template_params(dict(node.data.static_params or {}), state)
            try:
                res = await invoke_openapi_tool(
                    tool,
                    resolved_args,
                    auth_headers=auth_headers,
                    http_client=http_client,
                )
            except Exception as exc:
                if raw_secret and raw_secret in str(exc):
                    raise RuntimeError(_redact_secret(str(exc), raw_secret)) from None
                raise
            if raw_secret:
                res["output"] = _redact_value(res.get("output"), raw_secret)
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
            auth_headers, raw_secret = await _resolve_tool_auth_headers(
                node,
                api_key_resolver,
                oauth_token_resolver,
            )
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
                if raw_secret:
                    body = _redact_value(body, raw_secret)
                return {
                    "tool_kind": "http",
                    "status_code": response.status_code,
                    "ok": response.is_success,
                    "output": body,
                }
            except Exception as exc:
                if raw_secret and raw_secret in str(exc):
                    raise RuntimeError(_redact_secret(str(exc), raw_secret)) from None
                raise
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

            try:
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
            except Exception as exc:
                if api_key and api_key in str(exc):
                    raise RuntimeError(_redact_secret(str(exc), api_key)) from None
                raise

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
                "estimated_cost_usd": round(
                    float(getattr(img_res, "estimated_cost_usd", 0.0) or 0.0), 6
                ),
            }

        raise ValueError(f"Unsupported tool_kind: {tool_kind}")

    return execute_tool


class DefaultAgentToolProvider:
    """Run-scoped tenant-isolated tool discovery and invocation provider for AgentNodes."""

    def __init__(
        self,
        db: AsyncSession,
        tenant_id: UUID,
        workspace_id: UUID,
        *,
        http_client: httpx.AsyncClient | None = None,
        api_key_resolver: ApiKeyResolver | None = None,
        oauth_token_resolver: OAuthTokenResolver | None = None,
    ) -> None:
        self._db = db
        self._tenant_id = tenant_id
        self._workspace_id = workspace_id
        self._http_client = http_client
        self._api_key_resolver = api_key_resolver
        self._oauth_token_resolver = oauth_token_resolver
        self._server_tools_cache: dict[UUID, list[DynamicToolSpec]] = {}
        self._openapi_cache: dict[
            tuple[str, UUID | None, UUID | None, str, str],
            tuple[list[DynamicToolSpec], str],
        ] = {}
        self._bindings: dict[
            str, _McpToolBinding | _OpenApiToolBinding | _HttpToolBinding
        ] = {}
        self._exposed_names: dict[tuple[Any, ...], str] = {}

    def _register_binding(
        self,
        source_key: tuple[Any, ...],
        raw_spec: DynamicToolSpec,
        binding: _McpToolBinding | _OpenApiToolBinding | _HttpToolBinding,
    ) -> DynamicToolSpec:
        """Register a tool binding with deterministic duplicate-name disambiguation."""
        exposed = self._exposed_names.get(source_key)
        if exposed is None:
            exposed = _disambiguate_tool_name(raw_spec.name, set(self._bindings.keys()))
            self._exposed_names[source_key] = exposed
            self._bindings[exposed] = binding
        if exposed == raw_spec.name:
            return raw_spec
        return DynamicToolSpec(
            name=exposed,
            description=raw_spec.description,
            parameters_schema=raw_spec.parameters_schema,
            source_kind=raw_spec.source_kind,
            metadata=raw_spec.metadata,
        )

    async def list_tools(
        self,
        mcp_server_ids: list[UUID],
        allowed_tool_names: list[str] | None = None,
    ) -> list[DynamicToolSpec]:
        """Discover and cache MCP tools across deduplicated active servers."""
        unique_ids = list(dict.fromkeys(mcp_server_ids))
        collected: list[DynamicToolSpec] = []
        allowed = set(allowed_tool_names) if allowed_tool_names else None

        for server_id in unique_ids:
            if server_id not in self._server_tools_cache:
                server = await _load_active_mcp_server(
                    self._db,
                    self._tenant_id,
                    self._workspace_id,
                    server_id,
                )
                headers = await _resolve_mcp_auth_headers(
                    server,
                    self._tenant_id,
                    self._oauth_token_resolver,
                )
                client = MCPClient(
                    transport=cast(Any, server.transport),
                    endpoint_or_command=server.endpoint_or_command,
                    auth_headers=headers,
                    http_client=self._http_client,
                )
                header_secrets = _extract_header_secrets(headers)
                try:
                    tools = await client.list_tools()
                except Exception as exc:
                    msg = str(exc)
                    redacted = _redact_secrets_in_text(msg, header_secrets)
                    if redacted != msg:
                        raise RuntimeError(redacted) from None
                    raise
                self._server_tools_cache[server_id] = tools
                for tool in tools:
                    self._register_binding(
                        ("mcp", server_id, tool.name),
                        tool,
                        _McpToolBinding(server=server, remote_name=tool.name),
                    )

            for tool in self._server_tools_cache[server_id]:
                exposed = self._exposed_names[("mcp", server_id, tool.name)]
                if allowed is not None and tool.name not in allowed and exposed not in allowed:
                    continue
                if exposed == tool.name:
                    collected.append(tool)
                else:
                    collected.append(
                        DynamicToolSpec(
                            name=exposed,
                            description=tool.description,
                            parameters_schema=tool.parameters_schema,
                            source_kind=tool.source_kind,
                            metadata=tool.metadata,
                        )
                    )

        return collected

    async def list_agent_tools(
        self,
        mcp_server_ids: list[UUID],
        allowed_tool_names: list[str] | None = None,
        *,
        openapi_tools: list[AgentOpenApiToolBinding] | None = None,
        http_tools: list[AgentHttpToolSpec] | None = None,
    ) -> list[DynamicToolSpec]:
        """Discover and merge MCP, OpenAPI, and custom HTTP tools with unique names.

        Note: `allowed_tool_names` filters MCP tools only. OpenAPI bindings use their own
        `binding.allowed_operations` filter, and explicitly configured HTTP tools are
        always enabled.
        """
        collected: list[DynamicToolSpec] = []
        seen_exposed: set[str] = set()

        def _append_unique(spec: DynamicToolSpec) -> None:
            if spec.name not in seen_exposed:
                seen_exposed.add(spec.name)
                collected.append(spec)

        if mcp_server_ids:
            for mcp_spec in await self.list_tools(mcp_server_ids, allowed_tool_names):
                _append_unique(mcp_spec)

        for binding in openapi_tools or []:
            cache_key = (
                binding.spec_url,
                binding.auth_api_key_id,
                binding.oauth_connection_id,
                binding.auth_header_name,
                binding.auth_scheme,
            )
            cached = self._openapi_cache.get(cache_key)
            if cached is None:
                auth_headers, raw_secret = await _resolve_auth_headers(
                    auth_api_key_id=binding.auth_api_key_id,
                    auth_header_name=binding.auth_header_name,
                    auth_scheme=binding.auth_scheme,
                    api_key_resolver=self._api_key_resolver,
                    oauth_connection_id=binding.oauth_connection_id,
                    oauth_token_resolver=self._oauth_token_resolver,
                )
                try:
                    spec, base_url = await fetch_openapi_spec(
                        binding.spec_url,
                        auth_headers=auth_headers,
                        http_client=self._http_client,
                    )
                except Exception as exc:
                    if raw_secret and raw_secret in str(exc):
                        raise RuntimeError(_redact_secret(str(exc), raw_secret)) from None
                    raise
                tools = parse_openapi_spec(spec, base_url=base_url)
                self._openapi_cache[cache_key] = (tools, base_url)
            else:
                tools, _base_url = cached

            allowed_ops = set(binding.allowed_operations) if binding.allowed_operations else None
            for op in tools:
                if allowed_ops is not None and op.name not in allowed_ops:
                    continue
                exposed_spec = self._register_binding(
                    ("openapi", cache_key, op.name),
                    op,
                    _OpenApiToolBinding(spec_tool=op, binding=binding),
                )
                _append_unique(exposed_spec)

        for http_spec in http_tools or []:
            source_key = (
                "http",
                http_spec.name,
                http_spec.method.upper(),
                http_spec.url,
                tuple(sorted((str(k), str(v)) for k, v in http_spec.headers.items())),
                http_spec.auth_api_key_id,
                http_spec.oauth_connection_id,
                http_spec.auth_header_name,
                http_spec.auth_scheme,
            )
            raw_spec = DynamicToolSpec(
                name=http_spec.name,
                description=http_spec.description,
                parameters_schema=dict(
                    http_spec.parameters_schema
                    or {"type": "object", "properties": {}}
                ),
                source_kind="openapi",
                metadata={
                    "transport": "http",
                    "method": http_spec.method.upper(),
                    "url": http_spec.url,
                },
            )
            exposed_spec = self._register_binding(
                source_key,
                raw_spec,
                _HttpToolBinding(spec=http_spec),
            )
            _append_unique(exposed_spec)

        return collected

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Invoke a discovered MCP, OpenAPI, or custom HTTP tool with freshly decrypted auth."""
        binding = self._bindings.get(tool_name)
        if binding is None:
            raise ValueError(f"Tool '{tool_name}' is not bound to any active MCP server.")

        if isinstance(binding, _McpToolBinding):
            headers = await _resolve_mcp_auth_headers(
                binding.server,
                self._tenant_id,
                self._oauth_token_resolver,
            )
            client = MCPClient(
                transport=cast(Any, binding.server.transport),
                endpoint_or_command=binding.server.endpoint_or_command,
                auth_headers=headers,
                http_client=self._http_client,
            )
            header_secrets = _extract_header_secrets(headers)
            try:
                return await client.call_tool(binding.remote_name, arguments)
            except Exception as exc:
                msg = str(exc)
                redacted = _redact_secrets_in_text(msg, header_secrets)
                if redacted != msg:
                    raise RuntimeError(redacted) from None
                raise

        if isinstance(binding, _OpenApiToolBinding):
            auth_headers, raw_secret = await _resolve_auth_headers(
                auth_api_key_id=binding.binding.auth_api_key_id,
                auth_header_name=binding.binding.auth_header_name,
                auth_scheme=binding.binding.auth_scheme,
                api_key_resolver=self._api_key_resolver,
                oauth_connection_id=binding.binding.oauth_connection_id,
                oauth_token_resolver=self._oauth_token_resolver,
            )
            try:
                res = await invoke_openapi_tool(
                    binding.spec_tool,
                    arguments,
                    auth_headers=auth_headers,
                    http_client=self._http_client,
                )
            except Exception as exc:
                if raw_secret and raw_secret in str(exc):
                    raise RuntimeError(_redact_secret(str(exc), raw_secret)) from None
                raise
            if raw_secret:
                res["output"] = _redact_value(res.get("output"), raw_secret)
            return res

        # Custom HTTP tool
        spec = binding.spec
        url = validate_http_url(spec.url)
        remaining = dict(arguments or {})
        placeholders = list(dict.fromkeys(_PATH_PARAM_RE.findall(url)))
        for p_name in placeholders:
            if p_name not in remaining:
                raise ValueError(f"Missing required path parameter '{p_name}'.")
            url = url.replace(f"{{{p_name}}}", quote(str(remaining.pop(p_name)), safe=""))
        url = validate_http_url(url)

        method = spec.method.upper()
        if method in ("GET", "DELETE"):
            query_params: dict[str, Any] | None = remaining or None
            json_body: dict[str, Any] | None = None
        else:
            query_params = None
            json_body = remaining or None

        headers = {str(k): str(v) for k, v in spec.headers.items()}
        auth_headers, raw_secret = await _resolve_auth_headers(
            auth_api_key_id=spec.auth_api_key_id,
            auth_header_name=spec.auth_header_name,
            auth_scheme=spec.auth_scheme,
            api_key_resolver=self._api_key_resolver,
            oauth_connection_id=spec.oauth_connection_id,
            oauth_token_resolver=self._oauth_token_resolver,
        )
        if auth_headers:
            auth_keys_lower = {k.lower() for k in auth_headers}
            headers = {
                k: v for k, v in headers.items() if k.lower() not in auth_keys_lower
            }
            headers.update(auth_headers)

        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=30.0)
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
            if raw_secret:
                body = _redact_value(body, raw_secret)
            return {
                "status_code": response.status_code,
                "ok": response.is_success,
                "output": body,
            }
        except Exception as exc:
            if raw_secret and raw_secret in str(exc):
                raise RuntimeError(_redact_secret(str(exc), raw_secret)) from None
            raise
        finally:
            if owns_client:
                await client.aclose()


def build_agent_tool_provider(
    db: AsyncSession,
    tenant_id: UUID,
    workspace_id: UUID,
    *,
    http_client: httpx.AsyncClient | None = None,
    api_key_resolver: ApiKeyResolver | None = None,
    oauth_token_resolver: OAuthTokenResolver | None = None,
) -> DefaultAgentToolProvider:
    """Factory creating a run-scoped DefaultAgentToolProvider."""
    return DefaultAgentToolProvider(
        db,
        tenant_id,
        workspace_id,
        http_client=http_client,
        api_key_resolver=api_key_resolver,
        oauth_token_resolver=oauth_token_resolver,
    )
