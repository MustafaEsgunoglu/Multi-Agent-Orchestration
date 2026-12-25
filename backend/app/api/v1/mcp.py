"""MCP server registry (AES-256-GCM encrypted auth headers) & OpenAPI tool preview."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import encrypt_secret
from app.core.oauth import resolve_valid_oauth_access_token
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import McpServer, OAuthConnection
from app.db.rls import get_tenant_db
from app.engine.mcp_client import (
    MCPClient,
    fetch_openapi_spec,
    parse_openapi_spec,
    validate_http_url,
    validate_stdio_command,
)
from app.engine.tool_runtime import (
    _extract_header_secrets,
    _load_active_mcp_server,
    _redact_secrets_in_text,
    _resolve_mcp_auth_headers,
)

router = APIRouter(prefix="/integrations", tags=["integrations"])


class McpServerCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    transport: Literal["sse", "stdio"] = "sse"
    endpoint_or_command: str = Field(min_length=1, max_length=1000)
    auth_headers: dict[str, str] | None = None
    oauth_connection_id: UUID | None = None


class McpServerUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    transport: Literal["sse", "stdio"] | None = None
    endpoint_or_command: str | None = Field(default=None, min_length=1, max_length=1000)
    auth_headers: dict[str, str] | None = None
    clear_auth_headers: bool = False
    oauth_connection_id: UUID | None = None
    is_active: bool | None = None


class McpServerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    workspace_id: UUID
    name: str
    transport: str
    endpoint_or_command: str
    oauth_connection_id: UUID | None = None
    has_auth_headers: bool = False
    is_active: bool
    created_at: datetime


async def _validate_oauth_connection_scope(
    db: AsyncSession,
    *,
    oauth_connection_id: UUID | None,
    tenant_id: UUID,
    workspace_id: UUID,
) -> None:
    if oauth_connection_id is None:
        return
    conn = await db.scalar(
        select(OAuthConnection).where(
            OAuthConnection.id == oauth_connection_id,
            OAuthConnection.tenant_id == tenant_id,
            OAuthConnection.workspace_id == workspace_id,
        )
    )
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="OAuth connection not found.",
        )


class OpenApiImportRequest(BaseModel):
    spec: dict[str, Any] | None = None
    spec_url: str | None = None
    base_url: str | None = None


@router.post(
    "/mcp-servers",
    response_model=McpServerResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register_mcp_server(
    payload: McpServerCreateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> McpServerResponse:
    if payload.transport == "stdio":
        try:
            validate_stdio_command(payload.endpoint_or_command)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from None
    elif payload.transport == "sse":
        try:
            validate_http_url(payload.endpoint_or_command)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from None

    await _validate_oauth_connection_scope(
        db,
        oauth_connection_id=payload.oauth_connection_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
    )

    encrypted_headers = (
        encrypt_secret(json.dumps(payload.auth_headers), aad=str(ctx.tenant_id))
        if payload.auth_headers
        else None
    )
    server = McpServer(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name=payload.name,
        transport=payload.transport,
        endpoint_or_command=payload.endpoint_or_command,
        encrypted_auth_headers=encrypted_headers,
        oauth_connection_id=payload.oauth_connection_id,
    )
    db.add(server)
    await db.flush()
    resp = McpServerResponse.model_validate(server)
    resp.has_auth_headers = server.encrypted_auth_headers is not None
    return resp


@router.get("/mcp-servers", response_model=list[McpServerResponse])
async def list_mcp_servers(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> list[McpServerResponse]:
    rows = await db.scalars(
        select(McpServer)
        .where(McpServer.tenant_id == ctx.tenant_id, McpServer.workspace_id == ctx.workspace_id)
        .order_by(McpServer.created_at.desc())
    )
    results: list[McpServerResponse] = []
    for s in rows.all():
        item = McpServerResponse.model_validate(s)
        item.has_auth_headers = s.encrypted_auth_headers is not None
        results.append(item)
    return results


@router.patch("/mcp-servers/{server_id}", response_model=McpServerResponse)
async def update_mcp_server(
    server_id: UUID,
    payload: McpServerUpdateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> McpServerResponse:
    server = await db.scalar(
        select(McpServer).where(
            McpServer.id == server_id,
            McpServer.tenant_id == ctx.tenant_id,
            McpServer.workspace_id == ctx.workspace_id,
        )
    )
    if server is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP server not found.")

    effective_transport = payload.transport if payload.transport is not None else server.transport
    effective_command = (
        payload.endpoint_or_command
        if payload.endpoint_or_command is not None
        else server.endpoint_or_command
    )
    if effective_transport == "stdio" and (
        payload.transport is not None or payload.endpoint_or_command is not None
    ):
        try:
            validate_stdio_command(effective_command)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from None
    elif effective_transport == "sse" and (
        payload.transport is not None or payload.endpoint_or_command is not None
    ):
        try:
            validate_http_url(effective_command)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from None

    if payload.name is not None:
        server.name = payload.name
    if payload.transport is not None:
        server.transport = payload.transport
    if payload.endpoint_or_command is not None:
        server.endpoint_or_command = payload.endpoint_or_command
    if payload.is_active is not None:
        server.is_active = payload.is_active
    if "oauth_connection_id" in payload.model_fields_set:
        await _validate_oauth_connection_scope(
            db,
            oauth_connection_id=payload.oauth_connection_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
        )
        server.oauth_connection_id = payload.oauth_connection_id

    if payload.clear_auth_headers:
        server.encrypted_auth_headers = None
    elif payload.auth_headers is not None:
        server.encrypted_auth_headers = (
            encrypt_secret(json.dumps(payload.auth_headers), aad=str(ctx.tenant_id))
            if payload.auth_headers
            else None
        )

    await db.flush()
    resp = McpServerResponse.model_validate(server)
    resp.has_auth_headers = server.encrypted_auth_headers is not None
    return resp


@router.delete("/mcp-servers/{server_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mcp_server(
    server_id: UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> Response:
    server = await db.scalar(
        select(McpServer).where(
            McpServer.id == server_id,
            McpServer.tenant_id == ctx.tenant_id,
            McpServer.workspace_id == ctx.workspace_id,
        )
    )
    if server is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP server not found.")
    await db.delete(server)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/mcp-servers/{server_id}/tools")
async def list_mcp_server_tools(
    server_id: UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> dict[str, Any]:
    """Discover tools from an active workspace-scoped MCP server."""
    try:
        server = await _load_active_mcp_server(db, ctx.tenant_id, ctx.workspace_id, server_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Active MCP server not found.",
        ) from None

    async def _oauth_token_resolver(conn_id: UUID) -> str:
        return await resolve_valid_oauth_access_token(
            db, ctx.tenant_id, ctx.workspace_id, conn_id
        )

    try:
        headers = await _resolve_mcp_auth_headers(
            server,
            ctx.tenant_id,
            _oauth_token_resolver,
        )
    except (ValueError, RuntimeError) as exc:
        if server.oauth_connection_id is not None:
            await db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to resolve MCP authentication credentials: {exc}",
        ) from None

    if server.oauth_connection_id is not None:
        await db.commit()

    secret_values = _extract_header_secrets(headers)
    client = MCPClient(
        transport=server.transport,  # type: ignore[arg-type]
        endpoint_or_command=server.endpoint_or_command,
        auth_headers=headers,
    )
    try:
        tools = await client.list_tools()
    except Exception as exc:
        redacted = _redact_secrets_in_text(str(exc), secret_values)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to list tools from MCP server: {redacted}",
        ) from None

    return {
        "server_id": str(server.id),
        "tool_count": len(tools),
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "parameters_schema": t.parameters_schema,
                "metadata": t.metadata,
            }
            for t in tools
        ],
    }


@router.post("/openapi/preview-tools")
async def preview_openapi_tools(
    payload: OpenApiImportRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> dict[str, Any]:
    """Statelessly convert an OpenAPI/Swagger spec into DynamicToolSpec definitions."""
    _ = ctx
    if payload.spec is None and not payload.spec_url:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Provide either 'spec' or 'spec_url'.",
        )

    if payload.spec_url:
        try:
            spec, derived_base_url = await fetch_openapi_spec(payload.spec_url)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from None
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to fetch OpenAPI specification: {exc}",
            ) from None
        resolved_base = payload.base_url or derived_base_url
    else:
        if payload.spec is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Provide either 'spec' or 'spec_url'.",
            )
        spec = payload.spec
        resolved_base = payload.base_url

    tools = parse_openapi_spec(spec, base_url=resolved_base)
    return {
        "tool_count": len(tools),
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "parameters_schema": t.parameters_schema,
                "metadata": t.metadata,
            }
            for t in tools
        ],
    }
