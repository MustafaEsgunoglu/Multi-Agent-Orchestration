"""Targeted tests for Task 1: config guardrails, OAuth hardening, auth safety, models, and migration 0005."""

from __future__ import annotations

import base64
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from app.api.v1 import auth as auth_api
from app.api.v1 import copilot as copilot_api
from app.api.v1 import oauth as oauth_api
from app.core.config import (
    DEFAULT_INSECURE_JWT_SECRET,
    DEFAULT_INSECURE_MASTER_KEY,
    Settings,
)
from app.core.crypto import encrypt_secret
from app.core.oauth import (
    create_oauth_state_token,
    decode_oauth_state_token,
    generate_pkce_pair,
    resolve_valid_oauth_access_token,
)
from app.core.tenant import TenantContext
from app.db.models import RLS_PROTECTED_TABLES, CatalogEntry, DocumentChunk
from app.schemas.auth import RegisterRequest

STRONG_JWT_SECRET = "s" * 40
STRONG_MASTER_KEY = base64.urlsafe_b64encode(b"k" * 32).decode("ascii")


# 1. Settings validator tests
@pytest.mark.parametrize("env", ["staging", "production"])
def test_settings_rejects_default_jwt_in_non_dev(env: str) -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            app_env=env,
            jwt_secret_key=DEFAULT_INSECURE_JWT_SECRET,
            master_encryption_key=STRONG_MASTER_KEY,
        )


@pytest.mark.parametrize("env", ["staging", "production"])
def test_settings_rejects_short_jwt_in_non_dev(env: str) -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            app_env=env,
            jwt_secret_key="short-secret",
            master_encryption_key=STRONG_MASTER_KEY,
        )


@pytest.mark.parametrize("env", ["staging", "production"])
def test_settings_rejects_default_master_key_in_non_dev(env: str) -> None:
    with pytest.raises(ValidationError, match="MASTER_ENCRYPTION_KEY"):
        Settings(
            app_env=env,
            jwt_secret_key=STRONG_JWT_SECRET,
            master_encryption_key=DEFAULT_INSECURE_MASTER_KEY,
        )


@pytest.mark.parametrize("env", ["staging", "production"])
def test_settings_accepts_strong_secrets_in_non_dev(env: str) -> None:
    settings = Settings(
        app_env=env,
        jwt_secret_key=STRONG_JWT_SECRET,
        master_encryption_key=STRONG_MASTER_KEY,
    )
    assert settings.app_env == env


# 2. OAuth state token uses settings.jwt_algorithm
def test_oauth_state_token_uses_configured_jwt_algorithm() -> None:
    fake_settings = Settings(
        app_env="test",
        jwt_secret_key=STRONG_JWT_SECRET,
        jwt_algorithm="HS384",
        master_encryption_key=STRONG_MASTER_KEY,
        oauth_frontend_return_url="http://localhost:3000",
        cors_origins=["http://localhost:3000"],
    )
    code_verifier, _ = generate_pkce_pair()
    conn_id = uuid4()
    tenant_id = uuid4()
    workspace_id = uuid4()

    with patch("app.core.oauth.get_settings", return_value=fake_settings):
        token = create_oauth_state_token(
            connection_id=conn_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            code_verifier=code_verifier,
            return_to="http://localhost:3000/settings",
        )
        header = jwt.get_unverified_header(token)
        assert header["alg"] == "HS384"

        decoded = decode_oauth_state_token(token)
        assert decoded["connection_id"] == conn_id
        assert decoded["tenant_id"] == tenant_id
        assert decoded["workspace_id"] == workspace_id
        assert decoded["code_verifier"] == code_verifier


# 3. OAuth refresh clears expires_at when expires_in is omitted
@pytest.mark.asyncio
async def test_resolve_valid_oauth_access_token_clears_expires_at_when_omitted() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    conn_id = uuid4()
    conn = SimpleNamespace(
        id=conn_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        provider="github",
        encrypted_access_token=encrypt_secret("old-access", aad=str(tenant_id)),
        encrypted_refresh_token=encrypt_secret("old-refresh", aad=str(tenant_id)),
        token_type="Bearer",
        expires_at=datetime.now(UTC) - timedelta(seconds=10),
        status="connected",
        last_error=None,
    )

    fake_result = MagicMock()
    fake_result.scalar_one_or_none.return_value = conn
    fake_db = AsyncMock()
    fake_db.execute.return_value = fake_result

    with patch(
        "app.core.oauth.refresh_oauth_token",
        new=AsyncMock(return_value={"access_token": "new-access", "token_type": "Bearer"}),
    ):
        token = await resolve_valid_oauth_access_token(
            fake_db, tenant_id, workspace_id, conn_id
        )

    assert token == "new-access"
    assert conn.expires_at is None
    assert conn.status == "connected"


@pytest.mark.asyncio
async def test_manual_refresh_oauth_connection_clears_expires_at_when_omitted() -> None:
    now = datetime.now(UTC)
    tenant_id = uuid4()
    workspace_id = uuid4()
    conn_id = uuid4()
    ctx = TenantContext(
        user_id=uuid4(),
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        role="owner",
    )
    conn = SimpleNamespace(
        id=conn_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        name="GitHub Conn",
        provider="github",
        authorization_url="https://github.com/login/oauth/authorize",
        token_url="https://github.com/login/oauth/access_token",
        scopes=["read:user"],
        client_id="client-id",
        encrypted_client_secret=None,
        encrypted_access_token=encrypt_secret("old-access", aad=str(tenant_id)),
        encrypted_refresh_token=encrypt_secret("old-refresh", aad=str(tenant_id)),
        token_type="Bearer",
        expires_at=now - timedelta(seconds=30),
        status="connected",
        last_error=None,
        created_at=now,
        updated_at=now,
    )
    fake_db = AsyncMock()
    fake_db.scalar.return_value = conn

    with patch(
        "app.api.v1.oauth.refresh_oauth_token",
        new=AsyncMock(return_value={"access_token": "new-access", "token_type": "Bearer"}),
    ):
        resp = await oauth_api.manual_refresh_oauth_connection(
            connection_id=conn_id,
            ctx=ctx,
            db=fake_db,
        )

    assert conn.expires_at is None
    assert resp.expires_at is None
    assert resp.status == "connected"


# 4. auth.py: IntegrityError -> 409 on register, inactive user -> 401 on get_me
@pytest.mark.asyncio
async def test_register_returns_409_on_integrity_error() -> None:
    fake_db = AsyncMock()
    fake_db.scalar.return_value = None
    fake_db.add = MagicMock()
    # Flush 1: tenant, Flush 2: workspace, Flush 3: user -> IntegrityError
    fake_db.flush.side_effect = [None, None, IntegrityError("stmt", "params", Exception("dup"))]

    payload = RegisterRequest(
        organization_name="Acme Org",
        full_name="Alice Example",
        email="alice@example.com",
        password="strong-password-123",
    )

    with pytest.raises(HTTPException) as exc_info:
        await auth_api.register(payload=payload, db=fake_db)

    assert exc_info.value.status_code == 409
    assert "already exists" in exc_info.value.detail.lower()


@pytest.mark.asyncio
async def test_get_me_returns_401_for_inactive_user() -> None:
    ctx = TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="member",
    )
    inactive_user = SimpleNamespace(
        id=ctx.user_id,
        email="inactive@example.com",
        full_name="Inactive User",
        is_active=False,
    )
    fake_db = AsyncMock()
    fake_db.scalar.return_value = inactive_user

    with pytest.raises(HTTPException) as exc_info:
        await auth_api.get_me(ctx=ctx, db=fake_db)

    assert exc_info.value.status_code == 401
    assert "inactive" in exc_info.value.detail.lower()


# 5. copilot.py: generate_workflow_dev sanitizes unexpected exceptions
@pytest.mark.asyncio
async def test_copilot_generate_dev_sanitizes_exception_message() -> None:
    secret_marker = "sk-SUPER-SECRET-KEY-LEAK"
    dev_settings = Settings(app_env="development", deepseek_api_key=secret_marker)
    payload = copilot_api.CopilotGenerateRequest(
        prompt="Create a workflow that summarizes emails.",
        provider="deepseek",
        model="deepseek-chat",
    )

    with (
        patch("app.api.v1.copilot.get_settings", return_value=dev_settings),
        patch(
            "app.api.v1.copilot.generate_workflow_from_prompt",
            new=AsyncMock(side_effect=RuntimeError(f"boom with key {secret_marker}")),
        ),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await copilot_api.generate_workflow_dev(payload)

    assert exc_info.value.status_code == 502
    assert secret_marker not in exc_info.value.detail
    assert exc_info.value.detail == "Copilot generation failed (RuntimeError)."


# 6. models.py: RLS_PROTECTED_TABLES includes "users" and GIN indexes exist
def test_models_users_rls_and_gin_indexes() -> None:
    assert "users" in RLS_PROTECTED_TABLES

    catalog_indexes = {idx.name: idx for idx in CatalogEntry.__table__.indexes}
    assert "ix_catalog_entries_search_vector" in catalog_indexes
    assert catalog_indexes["ix_catalog_entries_search_vector"].dialect_options["postgresql"][
        "using"
    ] == "gin"

    chunk_indexes = {idx.name: idx for idx in DocumentChunk.__table__.indexes}
    assert "ix_document_chunks_search_vector" in chunk_indexes
    assert chunk_indexes["ix_document_chunks_search_vector"].dialect_options["postgresql"][
        "using"
    ] == "gin"


# 7. Migration 0005 imports cleanly with expected revision chain
def test_migration_0005_metadata() -> None:
    migration_path = (
        Path(__file__).resolve().parent.parent
        / "app"
        / "db"
        / "alembic"
        / "versions"
        / "0005_users_rls_and_backfill.py"
    )
    spec = importlib.util.spec_from_file_location("m0005", migration_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.revision == "0005_users_rls_and_backfill"
    assert module.down_revision == "0004_oauth_connections"
    assert callable(module.upgrade)
    assert callable(module.downgrade)
