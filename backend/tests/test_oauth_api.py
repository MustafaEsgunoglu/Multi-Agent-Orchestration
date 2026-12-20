"""Tests for OAuth2 REST API and McpServer.oauth_connection_id support."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("MASTER_ENCRYPTION_KEY", "01" * 32)
os.environ.setdefault("JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars!!")

from app.api.v1 import mcp as mcp_api
from app.api.v1 import oauth as oauth_api
from app.core.config import get_settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.oauth import create_oauth_state_token, generate_pkce_pair
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import McpServer, OAuthConnection
from app.db.rls import get_tenant_db
from app.main import app


class _ScalarsResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return list(self._items)


class _FakeAsyncSession:
    """Minimal AsyncSession double filtering OAuthConnection and McpServer by tenant/workspace."""

    def __init__(
        self,
        *,
        connections: list[OAuthConnection] | None = None,
        servers: list[McpServer] | None = None,
    ) -> None:
        self.connections: list[OAuthConnection] = list(connections or [])
        self.servers: list[McpServer] = list(servers or [])
        self.flushed = False
        self.committed = False
        self.deleted: list[Any] = []
        self.tenant_context_set: UUID | None = None

    def _matches_scope(self, obj: Any, sql_text: str, param_values: set[Any]) -> bool:
        if "tenant_id" in sql_text and obj.tenant_id not in param_values:
            return False
        if "workspace_id" in sql_text and obj.workspace_id not in param_values:
            return False
        return True

    async def scalar(self, statement: Any) -> Any:
        compiled = statement.compile()
        sql_text = str(compiled).lower()
        param_values = set(compiled.params.values())

        if "from oauth_connections" in sql_text:
            for conn in self.connections:
                if (
                    "oauth_connections.id" in sql_text
                    and conn.id not in param_values
                ):
                    continue
                if self._matches_scope(conn, sql_text, param_values):
                    return conn
            return None

        if "from mcp_servers" in sql_text:
            for srv in self.servers:
                if "mcp_servers.id" in sql_text and srv.id not in param_values:
                    continue
                if self._matches_scope(srv, sql_text, param_values):
                    return srv
            return None

        return None

    async def scalars(self, statement: Any) -> _ScalarsResult:
        compiled = statement.compile()
        sql_text = str(compiled).lower()
        param_values = set(compiled.params.values())

        if "from oauth_connections" in sql_text:
            matched = [
                conn
                for conn in self.connections
                if self._matches_scope(conn, sql_text, param_values)
            ]
            return _ScalarsResult(matched)

        if "from mcp_servers" in sql_text:
            matched = [
                srv
                for srv in self.servers
                if self._matches_scope(srv, sql_text, param_values)
            ]
            return _ScalarsResult(matched)

        return _ScalarsResult([])

    def add(self, obj: Any) -> None:
        now = datetime.now(UTC)
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if getattr(obj, "updated_at", None) is None:
            obj.updated_at = now
        if isinstance(obj, OAuthConnection):
            if obj.scopes is None:
                obj.scopes = []
            if obj.token_type is None:
                obj.token_type = "Bearer"
            if obj.status is None:
                obj.status = "pending"
            self.connections.append(obj)
        elif isinstance(obj, McpServer):
            if obj.is_active is None:
                obj.is_active = True
            self.servers.append(obj)

    async def delete(self, obj: Any) -> None:
        self.deleted.append(obj)
        if obj in self.connections:
            self.connections.remove(obj)
        if obj in self.servers:
            self.servers.remove(obj)

    async def flush(self) -> None:
        self.flushed = True

    async def commit(self) -> None:
        self.committed = True

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql_text = str(statement).lower()
        if "set_config" in sql_text and params and "tenant_id" in params:
            self.tenant_context_set = UUID(str(params["tenant_id"]))
        return None


class _FakeSessionContextManager:
    def __init__(self, db: _FakeAsyncSession) -> None:
        self._db = db

    async def __aenter__(self) -> _FakeAsyncSession:
        return self._db

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _FakeTxContextManager:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _CallbackFakeSession(_FakeAsyncSession):
    def begin(self) -> _FakeTxContextManager:
        return _FakeTxContextManager()


def _make_ctx() -> TenantContext:
    return TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )


def _make_connection(
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    name: str = "My Google App",
    provider: str = "google",
    authorization_url: str = "https://accounts.google.com/o/oauth2/v2/auth",
    token_url: str = "https://oauth2.googleapis.com/token",
    scopes: list[str] | None = None,
    client_id: str | None = "client-123",
    client_secret: str | None = "secret-xyz",
    access_token: str | None = None,
    refresh_token: str | None = None,
    expires_at: datetime | None = None,
    status: str = "pending",
) -> OAuthConnection:
    return OAuthConnection(
        id=uuid4(),
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        name=name,
        provider=provider,
        authorization_url=authorization_url,
        token_url=token_url,
        scopes=scopes if scopes is not None else ["openid", "email"],
        client_id=client_id,
        encrypted_client_secret=(
            encrypt_secret(client_secret, aad=str(tenant_id)) if client_secret else None
        ),
        encrypted_access_token=(
            encrypt_secret(access_token, aad=str(tenant_id)) if access_token else None
        ),
        encrypted_refresh_token=(
            encrypt_secret(refresh_token, aad=str(tenant_id)) if refresh_token else None
        ),
        token_type="Bearer",
        expires_at=expires_at,
        status=status,
        last_error=None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def _override_deps(ctx: TenantContext, db: _FakeAsyncSession) -> None:
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: db


@pytest.mark.asyncio
async def test_get_oauth_presets() -> None:
    ctx = _make_ctx()
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/v1/integrations/oauth-presets")
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    presets = resp.json()
    assert isinstance(presets, list)
    by_provider = {p["provider"]: p for p in presets}
    assert set(by_provider.keys()) == {"google", "github", "slack", "notion", "custom"}
    for item in presets:
        assert set(item.keys()) == {
            "provider",
            "label",
            "authorization_url",
            "token_url",
            "default_scopes",
            "platform_configured",
        }
        assert isinstance(item["platform_configured"], bool)


@pytest.mark.asyncio
async def test_oauth_connection_crud_never_leaks_secrets() -> None:
    ctx = _make_ctx()
    fake_db = _FakeAsyncSession()
    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # CREATE
            create_resp = await client.post(
                "/api/v1/integrations/oauth-connections",
                json={
                    "name": "Google Workspace",
                    "provider": "google",
                    "client_id": "g-client-id",
                    "client_secret": "super-secret-client-value",
                    "scopes": ["openid", "email"],
                },
            )
            assert create_resp.status_code == 201
            created = create_resp.json()
            conn_id = created["id"]
            assert created["name"] == "Google Workspace"
            assert created["provider"] == "google"
            assert created["authorization_url"] == "https://accounts.google.com/o/oauth2/v2/auth"
            assert created["token_url"] == "https://oauth2.googleapis.com/token"
            assert created["has_client_secret"] is True
            assert created["has_access_token"] is False
            assert created["has_refresh_token"] is False
            assert "super-secret-client-value" not in create_resp.text
            assert "encrypted_client_secret" not in created
            assert "client_secret" not in created

            # Stored encrypted with tenant AAD
            stored = fake_db.connections[0]
            assert stored.encrypted_client_secret is not None
            assert (
                decrypt_secret(stored.encrypted_client_secret, aad=str(ctx.tenant_id))
                == "super-secret-client-value"
            )

            # LIST
            list_resp = await client.get("/api/v1/integrations/oauth-connections")
            assert list_resp.status_code == 200
            items = list_resp.json()
            assert len(items) == 1
            assert items[0]["id"] == conn_id
            assert "super-secret-client-value" not in list_resp.text

            # PATCH update name + clear_client_secret
            patch_resp = await client.patch(
                f"/api/v1/integrations/oauth-connections/{conn_id}",
                json={
                    "name": "Google Workspace v2",
                    "clear_client_secret": True,
                },
            )
            assert patch_resp.status_code == 200
            patched = patch_resp.json()
            assert patched["name"] == "Google Workspace v2"
            assert patched["has_client_secret"] is False
            assert stored.encrypted_client_secret is None

            # DELETE
            del_resp = await client.delete(f"/api/v1/integrations/oauth-connections/{conn_id}")
            assert del_resp.status_code == 204
            assert fake_db.connections == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_oauth_connection_ssrf_and_custom_url_validation() -> None:
    ctx = _make_ctx()
    existing = _make_connection(tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id)
    fake_db = _FakeAsyncSession(connections=[existing])
    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # custom missing URLs -> 400
            missing_resp = await client.post(
                "/api/v1/integrations/oauth-connections",
                json={"name": "Custom App", "provider": "custom"},
            )
            assert missing_resp.status_code == 400

            # file:// on create -> 400
            bad_create = await client.post(
                "/api/v1/integrations/oauth-connections",
                json={
                    "name": "Bad SSRF",
                    "provider": "custom",
                    "authorization_url": "file:///etc/passwd",
                    "token_url": "https://example.com/token",
                },
            )
            assert bad_create.status_code == 400

            # file:// token_url on create -> 400
            bad_create_token = await client.post(
                "/api/v1/integrations/oauth-connections",
                json={
                    "name": "Bad Token SSRF",
                    "provider": "custom",
                    "authorization_url": "https://example.com/auth",
                    "token_url": "file:///etc/hosts",
                },
            )
            assert bad_create_token.status_code == 400

            # file:// on update -> 400
            bad_patch = await client.patch(
                f"/api/v1/integrations/oauth-connections/{existing.id}",
                json={"token_url": "file:///etc/shadow"},
            )
            assert bad_patch.status_code == 400

            # link-local metadata SSRF blocked in production
            settings = get_settings()
            orig_env = settings.app_env
            settings.app_env = "production"
            try:
                prod_ssrf = await client.post(
                    "/api/v1/integrations/oauth-connections",
                    json={
                        "name": "Prod SSRF",
                        "provider": "custom",
                        "authorization_url": "https://example.com/auth",
                        "token_url": "http://169.254.169.254/latest/meta-data/",
                    },
                )
                assert prod_ssrf.status_code == 400
            finally:
                settings.app_env = orig_env
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_authorize_returns_pkce_s256_url_and_blocks_open_redirect() -> None:
    ctx = _make_ctx()
    conn = _make_connection(tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id)
    fake_db = _FakeAsyncSession(connections=[conn])
    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Open redirect rejected
            bad_resp = await client.post(
                f"/api/v1/integrations/oauth-connections/{conn.id}/authorize",
                json={"return_to": "https://evil.example.com/steal"},
            )
            assert bad_resp.status_code == 400

            # Valid return_to succeeds
            settings = get_settings()
            ok_resp = await client.post(
                f"/api/v1/integrations/oauth-connections/{conn.id}/authorize",
                json={"return_to": settings.oauth_frontend_return_url},
            )
            assert ok_resp.status_code == 200
            body = ok_resp.json()
            assert body["expires_in"] == 600
            parsed = urlsplit(body["authorize_url"])
            qs = parse_qs(parsed.query)
            assert qs["code_challenge_method"] == ["S256"]
            assert len(qs["code_challenge"][0]) >= 43
            assert qs["state"][0]
            assert qs["client_id"] == ["client-123"]
            assert qs["response_type"] == ["code"]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_callback_success_encrypts_tokens_and_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    conn = _make_connection(tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id)
    fake_db = _CallbackFakeSession(connections=[conn])
    verifier, _ = generate_pkce_pair()
    settings = get_settings()
    return_to = f"{settings.oauth_frontend_return_url.rstrip('/')}/studio?tab=tools"

    state = create_oauth_state_token(
        connection_id=conn.id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        code_verifier=verifier,
        return_to=return_to,
    )

    async def _fake_exchange(**kwargs: Any) -> dict[str, Any]:
        assert kwargs["code"] == "auth-code-123"
        assert kwargs["code_verifier"] == verifier
        return {
            "access_token": "live-access-token-abc",
            "refresh_token": "live-refresh-token-xyz",
            "token_type": "Bearer",
            "expires_in": 3600,
        }

    monkeypatch.setattr(oauth_api, "get_session_factory", lambda: lambda: _FakeSessionContextManager(fake_db))
    monkeypatch.setattr(oauth_api, "exchange_code_for_tokens", _fake_exchange)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/integrations/oauth/callback",
            params={"code": "auth-code-123", "state": state},
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert fake_db.tenant_context_set == ctx.tenant_id
    location = resp.headers["location"]
    parsed = urlsplit(location)
    qs = parse_qs(parsed.query)
    assert qs["tab"] == ["tools"]
    assert qs["oauth_status"] == ["connected"]
    assert qs["connection_id"] == [str(conn.id)]
    assert conn.status == "connected"
    assert conn.last_error is None
    assert conn.expires_at is not None
    assert decrypt_secret(conn.encrypted_access_token or "", aad=str(ctx.tenant_id)) == "live-access-token-abc"
    assert decrypt_secret(conn.encrypted_refresh_token or "", aad=str(ctx.tenant_id)) == "live-refresh-token-xyz"


@pytest.mark.asyncio
async def test_callback_rejects_tampered_and_expired_state_without_db_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    conn = _make_connection(tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id)
    fake_db = _CallbackFakeSession(connections=[conn])
    db_touched = False

    def _fail_if_called() -> Any:
        nonlocal db_touched
        db_touched = True
        return lambda: _FakeSessionContextManager(fake_db)

    monkeypatch.setattr(oauth_api, "get_session_factory", _fail_if_called)

    verifier, _ = generate_pkce_pair()
    expired_state = create_oauth_state_token(
        connection_id=conn.id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        code_verifier=verifier,
        return_to=get_settings().oauth_frontend_return_url,
        ttl_seconds=-10,
    )

    # Also test tampered signature
    tampered_state = jwt.encode(
        {"purpose": "oauth_state", "tenant_id": str(ctx.tenant_id)},
        "wrong-secret-key-0123456789abcdef",
        algorithm="HS256",
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for bad_state in ("not-a-jwt", expired_state, tampered_state):
            resp = await client.get(
                "/api/v1/integrations/oauth/callback",
                params={"code": "some-code", "state": bad_state},
                follow_redirects=False,
            )
            assert resp.status_code == 400

    assert db_touched is False
    assert conn.status == "pending"
    assert conn.encrypted_access_token is None


@pytest.mark.asyncio
async def test_refresh_rotates_access_token_and_preserves_refresh_token_when_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    conn = _make_connection(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        access_token="old-access-token",
        refresh_token="existing-refresh-token",
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
        status="expired",
    )
    fake_db = _FakeAsyncSession(connections=[conn])

    async def _fake_refresh(**kwargs: Any) -> dict[str, Any]:
        assert kwargs["refresh_token"] == "existing-refresh-token"
        return {
            "access_token": "new-access-token",
            "token_type": "Bearer",
            "expires_in": 7200,
        }

    monkeypatch.setattr(oauth_api, "refresh_oauth_token", _fake_refresh)

    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/api/v1/integrations/oauth-connections/{conn.id}/refresh"
            )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "connected"
    assert body["has_access_token"] is True
    assert body["has_refresh_token"] is True
    assert "new-access-token" not in resp.text
    assert "existing-refresh-token" not in resp.text
    assert decrypt_secret(conn.encrypted_access_token or "", aad=str(ctx.tenant_id)) == "new-access-token"
    assert decrypt_secret(conn.encrypted_refresh_token or "", aad=str(ctx.tenant_id)) == "existing-refresh-token"


@pytest.mark.asyncio
async def test_refresh_without_refresh_token_returns_400_and_failure_returns_redacted_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    conn_no_rt = _make_connection(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        access_token="access-only",
        refresh_token=None,
        status="connected",
    )
    conn_fail = _make_connection(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        access_token="secret-old-at",
        refresh_token="secret-old-rt",
        status="connected",
    )
    fake_db = _FakeAsyncSession(connections=[conn_no_rt, conn_fail])

    async def _failing_refresh(**kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("Upstream failed with token secret-old-rt and secret-old-at")

    monkeypatch.setattr(oauth_api, "refresh_oauth_token", _failing_refresh)

    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.post(
                f"/api/v1/integrations/oauth-connections/{conn_no_rt.id}/refresh"
            )
            assert r1.status_code == 400

            r2 = await client.post(
                f"/api/v1/integrations/oauth-connections/{conn_fail.id}/refresh"
            )
            assert r2.status_code == 502
            assert fake_db.committed is True
            assert conn_fail.status == "expired"
            assert conn_fail.last_error is not None
            assert "[REDACTED]" in conn_fail.last_error
            assert "secret-old-rt" not in conn_fail.last_error
            assert "secret-old-at" not in conn_fail.last_error
            assert "secret-old-rt" not in r2.text
            assert "secret-old-at" not in r2.text
            assert "[REDACTED]" in r2.text
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_callback_provider_error_persists_redacted_error_and_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    conn = _make_connection(tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id)
    fake_db = _CallbackFakeSession(connections=[conn])
    verifier, _ = generate_pkce_pair()
    settings = get_settings()
    return_to = f"{settings.oauth_frontend_return_url.rstrip('/')}/studio?tab=tools"

    state = create_oauth_state_token(
        connection_id=conn.id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        code_verifier=verifier,
        return_to=return_to,
    )

    monkeypatch.setattr(
        oauth_api,
        "get_session_factory",
        lambda: lambda: _FakeSessionContextManager(fake_db),
    )

    sensitive_description = f"User denied access (debug verifier={verifier})"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/integrations/oauth/callback",
            params={
                "state": state,
                "error": "access_denied",
                "error_description": sensitive_description,
            },
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert fake_db.tenant_context_set == ctx.tenant_id
    assert conn.status == "error"
    assert conn.last_error is not None
    assert "[REDACTED]" in conn.last_error
    assert verifier not in conn.last_error

    location = resp.headers["location"]
    parsed = urlsplit(location)
    qs = parse_qs(parsed.query)
    assert qs["tab"] == ["tools"]
    assert qs["oauth_status"] == ["error"]
    assert qs["connection_id"] == [str(conn.id)]
    assert "error_description" not in qs
    assert "access_denied" not in location
    assert verifier not in location


@pytest.mark.asyncio
async def test_mcp_server_create_and_update_validate_oauth_connection_id() -> None:
    ctx = _make_ctx()
    valid_conn = _make_connection(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        status="connected",
    )
    other_tenant_conn = _make_connection(
        tenant_id=uuid4(),
        workspace_id=ctx.workspace_id,
        status="connected",
    )
    fake_db = _FakeAsyncSession(connections=[valid_conn, other_tenant_conn])
    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Cross-tenant oauth_connection_id rejected on create
            cross_resp = await client.post(
                "/api/v1/integrations/mcp-servers",
                json={
                    "name": "Cross MCP",
                    "transport": "sse",
                    "endpoint_or_command": "https://mcp.example.com/sse",
                    "oauth_connection_id": str(other_tenant_conn.id),
                },
            )
            assert cross_resp.status_code == 404

            # Missing oauth_connection_id rejected on create
            missing_resp = await client.post(
                "/api/v1/integrations/mcp-servers",
                json={
                    "name": "Missing MCP",
                    "transport": "sse",
                    "endpoint_or_command": "https://mcp.example.com/sse",
                    "oauth_connection_id": str(uuid4()),
                },
            )
            assert missing_resp.status_code == 404

            # Valid workspace-scoped oauth_connection_id accepted on create
            ok_create = await client.post(
                "/api/v1/integrations/mcp-servers",
                json={
                    "name": "OAuth MCP",
                    "transport": "sse",
                    "endpoint_or_command": "https://mcp.example.com/sse",
                    "oauth_connection_id": str(valid_conn.id),
                },
            )
            assert ok_create.status_code == 201
            created = ok_create.json()
            assert created["oauth_connection_id"] == str(valid_conn.id)
            server_id = created["id"]

            # Cross-tenant oauth_connection_id rejected on update
            cross_patch = await client.patch(
                f"/api/v1/integrations/mcp-servers/{server_id}",
                json={"oauth_connection_id": str(other_tenant_conn.id)},
            )
            assert cross_patch.status_code == 404

            # Clear via explicit null
            clear_patch = await client.patch(
                f"/api/v1/integrations/mcp-servers/{server_id}",
                json={"oauth_connection_id": None},
            )
            assert clear_patch.status_code == 200
            assert clear_patch.json()["oauth_connection_id"] is None

            # Re-attach valid connection on update
            reattach_patch = await client.patch(
                f"/api/v1/integrations/mcp-servers/{server_id}",
                json={"oauth_connection_id": str(valid_conn.id)},
            )
            assert reattach_patch.status_code == 200
            assert reattach_patch.json()["oauth_connection_id"] == str(valid_conn.id)
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_mcp_server_tools_resolves_oauth_token_and_redacts_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    oauth_token = "live-mcp-oauth-secret-999"
    conn = _make_connection(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        access_token=oauth_token,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        status="connected",
    )
    server = McpServer(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="OAuth MCP Server",
        transport="sse",
        endpoint_or_command="https://mcp.example.com/sse",
        encrypted_auth_headers=None,
        oauth_connection_id=conn.id,
        is_active=True,
        created_at=datetime.now(UTC),
    )
    fake_db = _FakeAsyncSession(connections=[conn], servers=[server])
    captured_headers: list[dict[str, str] | None] = []
    should_fail = False

    class _FakeTool:
        name = "list_repos"
        description = "List GitHub repositories"
        parameters_schema = {"type": "object", "properties": {}}
        metadata = {}

    class _FakeMCPClient:
        def __init__(
            self,
            *,
            transport: str,
            endpoint_or_command: str,
            auth_headers: dict[str, str] | None = None,
        ) -> None:
            _ = (transport, endpoint_or_command)
            captured_headers.append(auth_headers)

        async def list_tools(self) -> list[Any]:
            if should_fail:
                raise RuntimeError(
                    f"Upstream 401 rejected header Authorization: Bearer {oauth_token}"
                )
            return [_FakeTool()]

    async def _fake_load_server(db: Any, tenant_id: UUID, workspace_id: UUID, server_id: UUID) -> McpServer:
        _ = (db, tenant_id, workspace_id, server_id)
        return server

    async def _fake_resolve_token(db: Any, tenant_id: UUID, workspace_id: UUID, conn_id: UUID) -> str:
        assert db is fake_db
        assert tenant_id == ctx.tenant_id
        assert workspace_id == ctx.workspace_id
        assert conn_id == conn.id
        return oauth_token

    monkeypatch.setattr(mcp_api, "_load_active_mcp_server", _fake_load_server)
    monkeypatch.setattr(mcp_api, "resolve_valid_oauth_access_token", _fake_resolve_token)
    monkeypatch.setattr(mcp_api, "MCPClient", _FakeMCPClient)

    _override_deps(ctx, fake_db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Success path injects Bearer <token>
            ok_resp = await client.get(f"/api/v1/integrations/mcp-servers/{server.id}/tools")
            assert ok_resp.status_code == 200
            body = ok_resp.json()
            assert body["tool_count"] == 1
            assert body["tools"][0]["name"] == "list_repos"
            assert captured_headers[-1] == {"Authorization": f"Bearer {oauth_token}"}
            assert oauth_token not in ok_resp.text

            # Failure path redacts OAuth token in 502 detail
            should_fail = True
            fail_resp = await client.get(f"/api/v1/integrations/mcp-servers/{server.id}/tools")
            assert fail_resp.status_code == 502
            assert oauth_token not in fail_resp.text
            assert "[REDACTED]" in fail_resp.text
    finally:
        app.dependency_overrides.clear()
