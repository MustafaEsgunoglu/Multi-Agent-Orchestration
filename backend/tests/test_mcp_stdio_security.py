"""Tests for multi-tenant stdio MCP security policy and API enforcement."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("MASTER_ENCRYPTION_KEY", "01" * 32)

from app.core.config import Settings
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import McpServer
from app.db.rls import get_tenant_db
from app.engine.mcp_client import MCPClient, validate_stdio_command
from app.main import app


class _FakeAsyncSession:
    """Minimal AsyncSession double for MCP server register/update API tests."""

    def __init__(self, servers: list[McpServer] | None = None) -> None:
        self._servers = list(servers or [])
        self.added: list[McpServer] = []
        self.flushed = False

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = datetime.now(UTC)
        if getattr(obj, "is_active", None) is None:
            obj.is_active = True
        self._servers.append(obj)
        self.added.append(obj)

    async def scalar(self, statement: Any) -> McpServer | None:
        compiled = statement.compile()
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
    transport: str = "sse",
    endpoint_or_command: str = "https://mcp.example.com/sse",
) -> McpServer:
    return McpServer(
        id=uuid4(),
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        name="Test MCP",
        transport=transport,
        endpoint_or_command=endpoint_or_command,
        encrypted_auth_headers=None,
        is_active=True,
        created_at=datetime.now(UTC),
    )


def _override_deps(ctx: TenantContext, db: _FakeAsyncSession) -> None:
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: db


@pytest.mark.parametrize("bad_command", ["", "   ", "\t\n", '""', "''"])
def test_validate_stdio_command_rejects_empty(bad_command: str) -> None:
    with pytest.raises(ValueError):
        validate_stdio_command(bad_command)


@pytest.mark.parametrize(
    "bad_command",
    [
        "npx foo; rm -rf /",
        'python -c "x" && id',
        "cmd || id",
        "cmd | cat",
        "echo `id`",
        "echo $(whoami)",
    ],
)
def test_validate_stdio_command_rejects_shell_metacharacters(bad_command: str) -> None:
    with pytest.raises(ValueError):
        validate_stdio_command(bad_command)


def test_validate_stdio_command_rejects_unbalanced_quotes() -> None:
    with pytest.raises(ValueError):
        validate_stdio_command('npx "unterminated')


def test_validate_stdio_command_denies_production_when_disabled() -> None:
    prod_settings = Settings(app_env="production", allow_stdio_mcp=False)
    with patch("app.engine.mcp_client.get_settings", return_value=prod_settings):
        with pytest.raises(ValueError, match="disabled outside development/test"):
            validate_stdio_command("npx -y @modelcontextprotocol/server-filesystem")


def test_validate_stdio_command_allows_and_filters_allowlist_in_production() -> None:
    prod_settings = Settings(
        app_env="production",
        allow_stdio_mcp=True,
        allowed_stdio_commands=["npx"],
    )
    with patch("app.engine.mcp_client.get_settings", return_value=prod_settings):
        args = validate_stdio_command("npx -y @modelcontextprotocol/server-filesystem")
        assert args == ["npx", "-y", "@modelcontextprotocol/server-filesystem"]

        args_with_path = validate_stdio_command("/usr/local/bin/npx -y @acme/server")
        assert args_with_path == ["/usr/local/bin/npx", "-y", "@acme/server"]

        args_win_unquoted = validate_stdio_command(r"C:\Tools\bin\npx -y @acme/server")
        assert args_win_unquoted == [r"C:\Tools\bin\npx", "-y", "@acme/server"]

        args_win_quoted = validate_stdio_command(r'"C:\Program Files\nodejs\npx" -y @acme/server')
        assert args_win_quoted == [r"C:\Program Files\nodejs\npx", "-y", "@acme/server"]

        with pytest.raises(ValueError):
            validate_stdio_command("python -m http.server")


@pytest.mark.asyncio
async def test_mcp_client_stdio_validates_before_spawning_subprocess() -> None:
    prod_settings = Settings(
        app_env="production",
        allow_stdio_mcp=True,
        allowed_stdio_commands=["npx"],
    )
    client = MCPClient(
        transport="stdio",
        endpoint_or_command="python -m http.server",
    )
    spawn_called = False

    async def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
        nonlocal spawn_called
        spawn_called = True
        raise AssertionError("create_subprocess_exec should not be called")

    with (
        patch("app.engine.mcp_client.get_settings", return_value=prod_settings),
        patch.object(asyncio, "create_subprocess_exec", side_effect=_fail_if_called),
    ):
        with pytest.raises(ValueError):
            await client.list_tools()

    assert spawn_called is False


@pytest.mark.asyncio
async def test_post_mcp_server_rejects_invalid_and_disallowed_stdio_with_400() -> None:
    ctx = TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )
    fake_db = _FakeAsyncSession()
    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp_meta = await client.post(
                "/api/v1/integrations/mcp-servers",
                json={
                    "name": "Bad Stdio",
                    "transport": "stdio",
                    "endpoint_or_command": "npx foo; rm -rf /",
                },
            )
            assert resp_meta.status_code == 400
            assert fake_db.added == []

            prod_settings = Settings(app_env="production", allow_stdio_mcp=False)
            with patch("app.engine.mcp_client.get_settings", return_value=prod_settings):
                resp_prod = await client.post(
                    "/api/v1/integrations/mcp-servers",
                    json={
                        "name": "Prod Stdio",
                        "transport": "stdio",
                        "endpoint_or_command": "npx -y @acme/server",
                    },
                )
            assert resp_prod.status_code == 400
            assert fake_db.added == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_patch_mcp_server_rejects_invalid_and_disallowed_stdio_with_400() -> None:
    ctx = TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )
    stdio_server = _make_server(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        transport="stdio",
        endpoint_or_command="npx -y @acme/server",
    )
    sse_server = _make_server(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        transport="sse",
        endpoint_or_command="https://mcp.example.com/sse",
    )
    fake_db = _FakeAsyncSession([stdio_server, sse_server])
    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp_bad_cmd = await client.patch(
                f"/api/v1/integrations/mcp-servers/{stdio_server.id}",
                json={"endpoint_or_command": "echo $(whoami)"},
            )
            assert resp_bad_cmd.status_code == 400
            assert stdio_server.endpoint_or_command == "npx -y @acme/server"

            prod_settings = Settings(app_env="production", allow_stdio_mcp=False)
            with patch("app.engine.mcp_client.get_settings", return_value=prod_settings):
                resp_switch_transport = await client.patch(
                    f"/api/v1/integrations/mcp-servers/{sse_server.id}",
                    json={
                        "transport": "stdio",
                        "endpoint_or_command": "npx -y @acme/server",
                    },
                )
            assert resp_switch_transport.status_code == 400
            assert sse_server.transport == "sse"
            assert fake_db.flushed is False
    finally:
        app.dependency_overrides.clear()
