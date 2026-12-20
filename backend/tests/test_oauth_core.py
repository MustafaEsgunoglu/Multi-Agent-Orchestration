"""Unit tests for core OAuth2 + PKCE + state JWT + auto-refresh engine."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest

from app.core.config import get_settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.oauth import (
    OAUTH_PROVIDER_PRESETS,
    build_authorization_url,
    create_oauth_state_token,
    decode_oauth_state_token,
    exchange_code_for_tokens,
    generate_pkce_pair,
    refresh_oauth_token,
    resolve_oauth_client_credentials,
    resolve_valid_oauth_access_token,
    validate_return_to,
)
from app.db.models import OAuthConnection


class _FakeScalarResult:
    def __init__(self, item: Any) -> None:
        self._item = item

    def scalar_one_or_none(self) -> Any:
        return self._item


class _FakeAsyncSession:
    """Minimal AsyncSession stub enforcing (id, tenant_id, workspace_id) scoping."""

    def __init__(self, connections: list[OAuthConnection]) -> None:
        self._connections = connections
        self.flushed = False

    async def execute(self, stmt: Any) -> _FakeScalarResult:
        # Inspect compiled SQL params to ensure tenant/workspace/id filtering works.
        compiled = stmt.compile()
        params = compiled.params
        target_id = None
        target_tenant = None
        target_workspace = None
        for key, value in params.items():
            if key.startswith("id"):
                target_id = value
            elif key.startswith("tenant_id"):
                target_tenant = value
            elif key.startswith("workspace_id"):
                target_workspace = value

        for conn in self._connections:
            if (
                conn.id == target_id
                and conn.tenant_id == target_tenant
                and conn.workspace_id == target_workspace
            ):
                return _FakeScalarResult(conn)
        return _FakeScalarResult(None)

    async def flush(self) -> None:
        self.flushed = True


def _make_connection(
    *,
    tenant_id=None,
    workspace_id=None,
    provider: str = "google",
    authorization_url: str = "https://accounts.google.com/o/oauth2/v2/auth",
    token_url: str = "https://oauth2.googleapis.com/token",
    scopes: list[str] | None = None,
    client_id: str | None = "client-123",
    client_secret: str | None = "secret-xyz",
    access_token: str | None = "acc-token-1",
    refresh_token: str | None = "ref-token-1",
    expires_at: datetime | None = None,
    status: str = "connected",
) -> OAuthConnection:
    t_id = tenant_id or uuid4()
    w_id = workspace_id or uuid4()
    return OAuthConnection(
        id=uuid4(),
        tenant_id=t_id,
        workspace_id=w_id,
        name="Test OAuth",
        provider=provider,
        authorization_url=authorization_url,
        token_url=token_url,
        scopes=scopes if scopes is not None else ["openid", "email"],
        client_id=client_id,
        encrypted_client_secret=(
            encrypt_secret(client_secret, aad=str(t_id)) if client_secret else None
        ),
        encrypted_access_token=(
            encrypt_secret(access_token, aad=str(t_id)) if access_token else None
        ),
        encrypted_refresh_token=(
            encrypt_secret(refresh_token, aad=str(t_id)) if refresh_token else None
        ),
        token_type="Bearer",
        expires_at=expires_at,
        status=status,
    )


def test_pkce_pair_uses_s256_url_safe_no_padding() -> None:
    verifier, challenge = generate_pkce_pair()
    assert 43 <= len(verifier) <= 128
    assert "=" not in verifier
    assert "=" not in challenge
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected


def test_oauth_provider_presets_include_expected_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert set(OAUTH_PROVIDER_PRESETS.keys()) == {
        "google",
        "github",
        "slack",
        "notion",
        "custom",
    }
    google = OAUTH_PROVIDER_PRESETS["google"]
    assert google.authorization_url == "https://accounts.google.com/o/oauth2/v2/auth"
    assert google.token_url == "https://oauth2.googleapis.com/token"
    assert google.default_scopes == ("openid", "email", "profile")
    assert google.extra_auth_params == {"access_type": "offline", "prompt": "consent"}

    github = OAUTH_PROVIDER_PRESETS["github"]
    assert github.authorization_url == "https://github.com/login/oauth/authorize"
    assert github.token_url == "https://github.com/login/oauth/access_token"
    assert github.default_scopes == ("read:user", "repo")

    slack = OAUTH_PROVIDER_PRESETS["slack"]
    assert slack.authorization_url == "https://slack.com/oauth/v2/authorize"
    assert slack.token_url == "https://slack.com/api/oauth.v2.access"
    assert slack.default_scopes == ("chat:write", "channels:read")

    notion = OAUTH_PROVIDER_PRESETS["notion"]
    assert notion.authorization_url == "https://api.notion.com/v1/oauth/authorize"
    assert notion.token_url == "https://api.notion.com/v1/oauth/token"
    assert notion.extra_auth_params == {"owner": "user"}

    custom = OAUTH_PROVIDER_PRESETS["custom"]
    assert custom.authorization_url == ""
    assert custom.token_url == ""

    settings = get_settings()
    monkeypatch.setattr(settings, "oauth_google_client_id", "plat-google-id")
    monkeypatch.setattr(settings, "oauth_github_client_id", None)
    assert google.is_platform_configured() is True
    assert github.is_platform_configured() is False


def test_validate_return_to_allows_configured_origins_and_blocks_open_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "oauth_frontend_return_url", "http://localhost:3000")
    monkeypatch.setattr(
        settings,
        "cors_origins",
        ["http://localhost:3000", "https://app.example.com"],
    )

    assert validate_return_to(None) == "http://localhost:3000"
    assert validate_return_to("") == "http://localhost:3000"
    assert (
        validate_return_to("http://localhost:3000/studio/wf-1")
        == "http://localhost:3000/studio/wf-1"
    )
    assert (
        validate_return_to("https://app.example.com/settings?tab=oauth")
        == "https://app.example.com/settings?tab=oauth"
    )

    for bad_url in (
        "https://evil.com/callback",
        "//evil.com/phish",
        "javascript:alert(1)",
        "http://localhost:3000.evil.com/steal",
        "http://localhost:3000@evil.com",
        "http://localhost:3000/\r\nX-Injected: 1",
    ):
        with pytest.raises(ValueError):
            validate_return_to(bad_url)


def test_resolve_oauth_client_credentials_prefers_connection_then_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id = uuid4()
    conn = _make_connection(
        tenant_id=tenant_id,
        provider="google",
        client_id="tenant-client-id",
        client_secret="tenant-secret",
    )
    cid, csec = resolve_oauth_client_credentials(conn, tenant_id)
    assert cid == "tenant-client-id"
    assert csec == "tenant-secret"

    settings = get_settings()
    monkeypatch.setattr(settings, "oauth_google_client_id", "platform-id")
    monkeypatch.setattr(settings, "oauth_google_client_secret", "platform-secret")

    conn_no_creds = _make_connection(
        tenant_id=tenant_id,
        provider="google",
        client_id=None,
        client_secret=None,
    )
    cid, csec = resolve_oauth_client_credentials(conn_no_creds, tenant_id)
    assert cid == "platform-id"
    assert csec == "platform-secret"

    conn_custom_missing = _make_connection(
        tenant_id=tenant_id,
        provider="custom",
        client_id=None,
        client_secret=None,
    )
    with pytest.raises(ValueError):
        resolve_oauth_client_credentials(conn_custom_missing, tenant_id)


def test_state_token_roundtrip_encrypts_verifier_and_rejects_invalid() -> None:
    connection_id = uuid4()
    tenant_id = uuid4()
    workspace_id = uuid4()
    verifier, _ = generate_pkce_pair()
    return_to = "http://localhost:3000/studio/123"

    state = create_oauth_state_token(
        connection_id=connection_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        code_verifier=verifier,
        return_to=return_to,
        ttl_seconds=600,
    )

    # Raw JWT payload must NOT contain plaintext code_verifier.
    raw_payload = jwt.decode(state, options={"verify_signature": False})
    assert raw_payload["purpose"] == "oauth_state"
    assert raw_payload["code_verifier"] != verifier
    assert decrypt_secret(raw_payload["code_verifier"], aad=str(tenant_id)) == verifier

    decoded = decode_oauth_state_token(state)
    assert decoded["connection_id"] == connection_id
    assert decoded["tenant_id"] == tenant_id
    assert decoded["workspace_id"] == workspace_id
    assert decoded["code_verifier"] == verifier
    assert decoded["return_to"] == return_to

    # Tampered state is rejected.
    with pytest.raises(ValueError):
        decode_oauth_state_token(state + "tampered")

    # Expired state is rejected.
    expired_state = create_oauth_state_token(
        connection_id=connection_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        code_verifier=verifier,
        return_to=return_to,
        ttl_seconds=-5,
    )
    with pytest.raises(ValueError):
        decode_oauth_state_token(expired_state)

    # Wrong purpose is rejected.
    settings = get_settings()
    wrong_purpose = jwt.encode(
        {
            "purpose": "not_oauth_state",
            "connection_id": str(connection_id),
            "tenant_id": str(tenant_id),
            "workspace_id": str(workspace_id),
            "code_verifier": encrypt_secret(verifier, aad=str(tenant_id)),
            "return_to": return_to,
            "iat": int(datetime.now(UTC).timestamp()),
            "exp": int((datetime.now(UTC) + timedelta(minutes=10)).timestamp()),
        },
        settings.jwt_secret_key,
        algorithm="HS256",
    )
    with pytest.raises(ValueError):
        decode_oauth_state_token(wrong_purpose)


def test_build_authorization_url_and_ssrf_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id = uuid4()
    conn = _make_connection(
        tenant_id=tenant_id,
        provider="google",
        scopes=["openid", "email"],
    )
    url = build_authorization_url(
        connection=conn,
        tenant_id=tenant_id,
        redirect_uri="http://localhost:8000/api/v1/integrations/oauth/callback",
        state="signed-state",
        code_challenge="pkce-challenge",
    )
    parsed = urlsplit(url)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "accounts.google.com"
    assert query["response_type"] == ["code"]
    assert query["client_id"] == ["client-123"]
    assert query["redirect_uri"] == ["http://localhost:8000/api/v1/integrations/oauth/callback"]
    assert query["state"] == ["signed-state"]
    assert query["code_challenge"] == ["pkce-challenge"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["openid email"]
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]

    # SSRF rejection in production mode for private/loopback URL.
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "production")
    ssrf_conn = _make_connection(
        tenant_id=tenant_id,
        provider="custom",
        authorization_url="http://127.0.0.1:8080/auth",
        token_url="https://169.254.169.254/latest/meta-data",
    )
    with pytest.raises(ValueError):
        build_authorization_url(
            connection=ssrf_conn,
            tenant_id=tenant_id,
            redirect_uri="https://api.example.com/callback",
            state="signed-state",
            code_challenge="pkce-challenge",
        )


@pytest.mark.asyncio
async def test_exchange_code_for_tokens_standard_and_notion_basic_auth() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "access_token": "new-access-token",
                "refresh_token": "new-refresh-token",
                "token_type": "Bearer",
                "expires_in": 3600,
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        tenant_id = uuid4()
        google_conn = _make_connection(
            tenant_id=tenant_id,
            provider="google",
            client_id="g-id",
            client_secret="g-secret",
        )
        data = await exchange_code_for_tokens(
            connection=google_conn,
            tenant_id=tenant_id,
            code="auth-code-1",
            redirect_uri="http://localhost:8000/callback",
            code_verifier="verifier-1",
            http_client=client,
        )
        assert data["access_token"] == "new-access-token"
        assert captured[0].headers["accept"] == "application/json"
        body = parse_qs(captured[0].content.decode("utf-8"))
        assert body["grant_type"] == ["authorization_code"]
        assert body["client_id"] == ["g-id"]
        assert body["client_secret"] == ["g-secret"]
        assert body["code"] == ["auth-code-1"]
        assert body["code_verifier"] == ["verifier-1"]

        notion_conn = _make_connection(
            tenant_id=tenant_id,
            provider="notion",
            authorization_url="https://api.notion.com/v1/oauth/authorize",
            token_url="https://api.notion.com/v1/oauth/token",
            client_id="n-id",
            client_secret="n-secret",
        )
        await exchange_code_for_tokens(
            connection=notion_conn,
            tenant_id=tenant_id,
            code="notion-code",
            redirect_uri="http://localhost:8000/callback",
            code_verifier="verifier-2",
            http_client=client,
        )
        auth_header = captured[1].headers.get("authorization", "")
        expected_basic = base64.b64encode(b"n-id:n-secret").decode("ascii")
        assert auth_header == f"Basic {expected_basic}"


@pytest.mark.asyncio
async def test_exchange_and_refresh_redact_secrets_and_block_ssrf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            text=json.dumps(
                {
                    "error": "invalid_grant",
                    "error_description": "bad secret super-secret-val and ref super-refresh-val",
                }
            ),
        )

    transport = httpx.MockTransport(failing_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        tenant_id = uuid4()
        conn = _make_connection(
            tenant_id=tenant_id,
            client_secret="super-secret-val",
        )
        with pytest.raises(RuntimeError) as exc_info:
            await exchange_code_for_tokens(
                connection=conn,
                tenant_id=tenant_id,
                code="code-secret-val",
                redirect_uri="http://localhost:8000/callback",
                code_verifier="verifier-secret-val",
                http_client=client,
            )
        msg = str(exc_info.value)
        assert "super-secret-val" not in msg
        assert "code-secret-val" not in msg
        assert "verifier-secret-val" not in msg

        with pytest.raises(RuntimeError) as ref_exc:
            await refresh_oauth_token(
                connection=conn,
                tenant_id=tenant_id,
                refresh_token="super-refresh-val",
                http_client=client,
            )
        assert "super-refresh-val" not in str(ref_exc.value)
        assert "super-secret-val" not in str(ref_exc.value)

    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "production")
    ssrf_conn = _make_connection(token_url="http://127.0.0.1:9000/token")
    with pytest.raises(ValueError):
        await refresh_oauth_token(
            connection=ssrf_conn,
            tenant_id=ssrf_conn.tenant_id,
            refresh_token="rt",
        )


@pytest.mark.asyncio
async def test_notion_basic_auth_token_error_redacts_base64_credentials() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    basic_b64 = base64.b64encode(b"n-client-id:n-client-secret").decode("ascii")

    def notion_fail(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            text=f"invalid Authorization: Basic {basic_b64}",
        )

    conn = _make_connection(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        provider="notion",
        authorization_url="https://api.notion.com/v1/oauth/authorize",
        token_url="https://api.notion.com/v1/oauth/token",
        client_id="n-client-id",
        client_secret="n-client-secret",
        access_token="n-access",
        refresh_token="n-refresh",
        expires_at=datetime.now(UTC) - timedelta(seconds=10),
    )
    db = _FakeAsyncSession([conn])

    async with httpx.AsyncClient(transport=httpx.MockTransport(notion_fail)) as client:
        with pytest.raises(RuntimeError) as exc_info:
            await exchange_code_for_tokens(
                connection=conn,
                tenant_id=tenant_id,
                code="n-code",
                redirect_uri="http://localhost:8000/callback",
                code_verifier="n-verifier",
                http_client=client,
            )
        assert basic_b64 not in str(exc_info.value)

        with pytest.raises(RuntimeError) as refresh_exc:
            await resolve_valid_oauth_access_token(
                db,  # type: ignore[arg-type]
                tenant_id,
                workspace_id,
                conn.id,
                http_client=client,
            )
        assert basic_b64 not in str(refresh_exc.value)
        assert conn.last_error is not None
        assert basic_b64 not in conn.last_error


@pytest.mark.asyncio
async def test_resolve_valid_oauth_access_token_fresh_and_auto_refresh_preserves_refresh_token() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()

    # Fresh token (expires in 1 hour) -> no HTTP call.
    fresh_conn = _make_connection(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        access_token="fresh-token",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db = _FakeAsyncSession([fresh_conn])
    token = await resolve_valid_oauth_access_token(
        db, tenant_id, workspace_id, fresh_conn.id  # type: ignore[arg-type]
    )
    assert token == "fresh-token"

    # Expiring within 60s -> auto-refresh, omits refresh_token so old one must be preserved.
    expiring_conn = _make_connection(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        access_token="old-access",
        refresh_token="keep-this-refresh",
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    db2 = _FakeAsyncSession([expiring_conn])

    def refresh_ok(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": "rotated-access",
                "token_type": "Bearer",
                "expires_in": 7200,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(refresh_ok)) as client:
        new_token = await resolve_valid_oauth_access_token(
            db2,  # type: ignore[arg-type]
            tenant_id,
            workspace_id,
            expiring_conn.id,
            http_client=client,
        )

    assert new_token == "rotated-access"
    assert db2.flushed is True
    assert expiring_conn.status == "connected"
    assert expiring_conn.last_error is None
    assert decrypt_secret(expiring_conn.encrypted_access_token, aad=str(tenant_id)) == "rotated-access"  # type: ignore[arg-type]
    assert decrypt_secret(expiring_conn.encrypted_refresh_token, aad=str(tenant_id)) == "keep-this-refresh"  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_resolve_valid_oauth_access_token_refresh_failure_marks_expired_and_redacts() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    conn = _make_connection(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        access_token="old-secret-access",
        refresh_token="old-secret-refresh",
        client_secret="old-client-secret",
        expires_at=(datetime.now(UTC) - timedelta(seconds=10)).replace(tzinfo=None),  # naive UTC
    )
    db = _FakeAsyncSession([conn])

    def refresh_fail(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            text="revoked old-secret-refresh old-client-secret",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(refresh_fail)) as client:
        with pytest.raises(RuntimeError) as exc_info:
            await resolve_valid_oauth_access_token(
                db,  # type: ignore[arg-type]
                tenant_id,
                workspace_id,
                conn.id,
                http_client=client,
            )

    assert conn.status == "expired"
    assert db.flushed is True
    assert conn.last_error is not None
    assert "old-secret-refresh" not in conn.last_error
    assert "old-client-secret" not in conn.last_error
    assert "old-secret-refresh" not in str(exc_info.value)
    assert "old-client-secret" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_resolve_valid_oauth_access_token_denies_cross_tenant_and_missing_refresh() -> None:
    tenant_a = uuid4()
    tenant_b = uuid4()
    workspace_a = uuid4()
    conn = _make_connection(
        tenant_id=tenant_a,
        workspace_id=workspace_a,
        access_token="secret-a",
        refresh_token=None,
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    db = _FakeAsyncSession([conn])

    with pytest.raises(ValueError):
        await resolve_valid_oauth_access_token(
            db,  # type: ignore[arg-type]
            tenant_b,
            workspace_a,
            conn.id,
        )

    with pytest.raises(ValueError):
        await resolve_valid_oauth_access_token(
            db,  # type: ignore[arg-type]
            tenant_a,
            workspace_a,
            conn.id,
        )
    assert conn.status == "expired"
    assert db.flushed is True
