"""Tests for PATCH /api/v1/integrations/mcp-servers/{server_id}."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("MASTER_ENCRYPTION_KEY", "01" * 32)

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import McpServer
from app.db.rls import get_tenant_db
from app.main import app


class _FakeAsyncSession:
    """Minimal AsyncSession double filtering McpServer records by id/tenant/workspace."""

    def __init__(self, servers: list[McpServer]) -> None:
        self._servers = servers
        self.flushed = False

    async def scalar(self, statement: Any) -> McpServer | None:
        compiled = statement.compile()
        sql_text = str(compiled).lower()
        assert "mcp_servers.id" in sql_text
        assert "tenant_id" in sql_text
        assert "workspace_id" in sql_text
        param_values = set(compiled.params.values())
        for server in self._servers:
            if (
                server.id in param_values
                and server.tenant_id in param_values
                and server.workspace_id in param_values
            ):
                return server
        return None

    async def flush(self) -> None:
        self.flushed = True


def _make_server(
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    name: str = "CRM MCP",
    transport: str = "sse",
    endpoint_or_command: str = "https://mcp.example.com/sse",
    auth_headers: dict[str, str] | None = None,
    is_active: bool = True,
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
        name=name,
        transport=transport,
        endpoint_or_command=endpoint_or_command,
        encrypted_auth_headers=encrypted,
        is_active=is_active,
        created_at=datetime.now(UTC),
    )


def _override_deps(ctx: TenantContext, db: _FakeAsyncSession) -> None:
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: db


@pytest.mark.asyncio
async def test_patch_name_preserves_existing_auth_headers() -> None:
    ctx = TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )
    original_headers = {"Authorization": "Bearer initial-secret"}
    server = _make_server(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        auth_headers=original_headers,
    )
    original_ciphertext = server.encrypted_auth_headers
    fake_db = _FakeAsyncSession([server])

    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.patch(
                f"/api/v1/integrations/mcp-servers/{server.id}",
                json={"name": "CRM MCP v2"},
            )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "CRM MCP v2"
    assert body["has_auth_headers"] is True
    assert "auth_headers" not in body
    assert "encrypted_auth_headers" not in body
    assert "initial-secret" not in resp.text
    assert fake_db.flushed is True
    assert server.encrypted_auth_headers == original_ciphertext
    assert json.loads(decrypt_secret(server.encrypted_auth_headers or "", aad=str(ctx.tenant_id))) == original_headers


@pytest.mark.asyncio
async def test_patch_rotates_auth_headers_with_tenant_aad() -> None:
    ctx = TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )
    server = _make_server(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        auth_headers={"Authorization": "Bearer old-token"},
    )
    old_ciphertext = server.encrypted_auth_headers
    new_headers = {"Authorization": "Bearer new-token", "X-Org": "acme"}
    fake_db = _FakeAsyncSession([server])

    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.patch(
                f"/api/v1/integrations/mcp-servers/{server.id}",
                json={
                    "transport": "stdio",
                    "endpoint_or_command": "npx -y @acme/mcp-server",
                    "is_active": False,
                    "auth_headers": new_headers,
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    body = resp.json()
    assert body["transport"] == "stdio"
    assert body["endpoint_or_command"] == "npx -y @acme/mcp-server"
    assert body["is_active"] is False
    assert body["has_auth_headers"] is True
    assert "new-token" not in resp.text
    assert server.encrypted_auth_headers is not None
    assert server.encrypted_auth_headers != old_ciphertext
    decrypted = json.loads(decrypt_secret(server.encrypted_auth_headers, aad=str(ctx.tenant_id)))
    assert decrypted == new_headers


@pytest.mark.asyncio
async def test_patch_empty_auth_headers_dict_clears_secret() -> None:
    ctx = TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )
    server = _make_server(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        auth_headers={"X-API-Key": "secret"},
    )
    fake_db = _FakeAsyncSession([server])

    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.patch(
                f"/api/v1/integrations/mcp-servers/{server.id}",
                json={"auth_headers": {}},
            )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    assert resp.json()["has_auth_headers"] is False
    assert server.encrypted_auth_headers is None


@pytest.mark.asyncio
async def test_patch_clear_auth_headers_true_clears_secret() -> None:
    ctx = TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )
    server = _make_server(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        auth_headers={"Authorization": "Bearer secret"},
    )
    fake_db = _FakeAsyncSession([server])

    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.patch(
                f"/api/v1/integrations/mcp-servers/{server.id}",
                json={
                    "auth_headers": {"Authorization": "Bearer should-not-be-saved"},
                    "clear_auth_headers": True,
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    assert resp.json()["has_auth_headers"] is False
    assert server.encrypted_auth_headers is None


@pytest.mark.asyncio
async def test_patch_cross_tenant_or_missing_returns_404() -> None:
    ctx = TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )
    other_tenant_server = _make_server(
        tenant_id=uuid4(),
        workspace_id=ctx.workspace_id,
        auth_headers={"Authorization": "Bearer other"},
    )
    other_workspace_server = _make_server(
        tenant_id=ctx.tenant_id,
        workspace_id=uuid4(),
        auth_headers={"Authorization": "Bearer other-ws"},
    )
    fake_db = _FakeAsyncSession([other_tenant_server, other_workspace_server])

    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for target_id in (other_tenant_server.id, other_workspace_server.id, uuid4()):
                resp = await client.patch(
                    f"/api/v1/integrations/mcp-servers/{target_id}",
                    json={"name": "Hijacked"},
                )
                assert resp.status_code == 404
    finally:
        app.dependency_overrides.clear()

    assert other_tenant_server.name == "CRM MCP"
    assert other_workspace_server.name == "CRM MCP"
    assert fake_db.flushed is False
