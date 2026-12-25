"""OAuth2 + PKCE Connection Hub REST API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.oauth import (
    DEFAULT_STATE_TTL_SECONDS,
    GOOGLE_CALENDAR_READONLY_SCOPE,
    OAUTH_PROVIDER_PRESETS,
    _redact_secrets,
    build_authorization_url,
    create_oauth_state_token,
    decode_oauth_state_token,
    exchange_code_for_tokens,
    generate_pkce_pair,
    grants_google_calendar,
    refresh_oauth_token,
    validate_return_to,
)
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.base import get_session_factory
from app.db.models import OAuthConnection
from app.db.rls import get_tenant_db, set_tenant_context
from app.engine.mcp_client import validate_http_url

router = APIRouter(prefix="/integrations", tags=["integrations"])

OAuthProviderLiteral = Literal["google", "github", "slack", "notion", "custom"]


class OAuthPresetResponse(BaseModel):
    provider: str
    label: str
    authorization_url: str
    token_url: str
    default_scopes: list[str]
    platform_configured: bool


class OAuthConnectionCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    provider: OAuthProviderLiteral
    authorization_url: str | None = Field(default=None, max_length=2000)
    token_url: str | None = Field(default=None, max_length=2000)
    scopes: list[str] | None = None
    client_id: str | None = Field(default=None, max_length=255)
    client_secret: str | None = Field(default=None, max_length=2000)


class OAuthConnectionUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    authorization_url: str | None = Field(default=None, max_length=2000)
    token_url: str | None = Field(default=None, max_length=2000)
    scopes: list[str] | None = None
    client_id: str | None = Field(default=None, max_length=255)
    client_secret: str | None = Field(default=None, max_length=2000)
    clear_client_secret: bool = False


class OAuthConnectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    workspace_id: UUID
    name: str
    provider: str
    authorization_url: str
    token_url: str
    scopes: list[str] = Field(default_factory=list)
    client_id: str | None = None
    token_type: str
    expires_at: datetime | None = None
    status: str
    last_error: str | None = None
    has_client_secret: bool = False
    has_access_token: bool = False
    has_refresh_token: bool = False
    created_at: datetime
    updated_at: datetime


class OAuthAuthorizeRequest(BaseModel):
    return_to: str | None = Field(default=None, max_length=2000)


class OAuthAuthorizeResponse(BaseModel):
    authorize_url: str
    expires_in: int = DEFAULT_STATE_TTL_SECONDS


class GoogleCalendarConnectResponse(OAuthAuthorizeResponse):
    connection_id: UUID


def _to_connection_response(conn: OAuthConnection) -> OAuthConnectionResponse:
    return OAuthConnectionResponse(
        id=conn.id,
        tenant_id=conn.tenant_id,
        workspace_id=conn.workspace_id,
        name=conn.name,
        provider=conn.provider,
        authorization_url=conn.authorization_url,
        token_url=conn.token_url,
        scopes=list(conn.scopes or []),
        client_id=conn.client_id,
        token_type=conn.token_type,
        expires_at=conn.expires_at,
        status=conn.status,
        last_error=conn.last_error,
        has_client_secret=bool(conn.encrypted_client_secret),
        has_access_token=bool(conn.encrypted_access_token),
        has_refresh_token=bool(conn.encrypted_refresh_token),
        created_at=conn.created_at,
        updated_at=conn.updated_at,
    )


def _append_query_params(url: str, extra_params: dict[str, str]) -> str:
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    params.update(extra_params)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


def _build_callback_redirect_uri() -> str:
    settings = get_settings()
    return f"{settings.oauth_callback_base_url.rstrip('/')}{settings.api_v1_prefix}/integrations/oauth/callback"


async def _get_scoped_connection(
    db: AsyncSession,
    *,
    connection_id: UUID,
    tenant_id: UUID,
    workspace_id: UUID,
) -> OAuthConnection:
    conn = await db.scalar(
        select(OAuthConnection).where(
            OAuthConnection.id == connection_id,
            OAuthConnection.tenant_id == tenant_id,
            OAuthConnection.workspace_id == workspace_id,
        )
    )
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="OAuth connection not found.",
        )
    return conn


@router.get("/oauth-presets", response_model=list[OAuthPresetResponse])
async def list_oauth_presets(
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> list[OAuthPresetResponse]:
    """Return built-in OAuth2 provider presets with platform configuration status."""
    _ = ctx
    return [
        OAuthPresetResponse(
            provider=preset.provider,
            label=preset.label,
            authorization_url=preset.authorization_url,
            token_url=preset.token_url,
            default_scopes=list(preset.default_scopes),
            platform_configured=preset.is_platform_configured(),
        )
        for preset in OAUTH_PROVIDER_PRESETS.values()
    ]


@router.post(
    "/oauth-connections",
    response_model=OAuthConnectionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_oauth_connection(
    payload: OAuthConnectionCreateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> OAuthConnectionResponse:
    """Create a workspace-scoped OAuth2 connection with encrypted client secret."""
    preset = OAUTH_PROVIDER_PRESETS[payload.provider]

    raw_auth_url = (payload.authorization_url or "").strip() or preset.authorization_url
    raw_token_url = (payload.token_url or "").strip() or preset.token_url
    if not raw_auth_url or not raw_token_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="authorization_url and token_url are required for custom OAuth2 providers.",
        )

    try:
        validated_auth_url = validate_http_url(raw_auth_url)
        validated_token_url = validate_http_url(raw_token_url)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None

    scopes = (
        [s.strip() for s in payload.scopes if s and s.strip()]
        if payload.scopes is not None
        else list(preset.default_scopes)
    )
    client_id = payload.client_id.strip() if payload.client_id and payload.client_id.strip() else None
    encrypted_client_secret = (
        encrypt_secret(payload.client_secret, aad=str(ctx.tenant_id))
        if payload.client_secret
        else None
    )

    conn = OAuthConnection(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name=payload.name.strip(),
        provider=payload.provider,
        authorization_url=validated_auth_url,
        token_url=validated_token_url,
        scopes=scopes,
        client_id=client_id,
        encrypted_client_secret=encrypted_client_secret,
        token_type="Bearer",
        status="pending",
    )
    db.add(conn)
    await db.flush()
    return _to_connection_response(conn)


@router.get("/oauth-connections", response_model=list[OAuthConnectionResponse])
async def list_oauth_connections(
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> list[OAuthConnectionResponse]:
    """List OAuth2 connections scoped to the active tenant and workspace."""
    rows = await db.scalars(
        select(OAuthConnection)
        .where(
            OAuthConnection.tenant_id == ctx.tenant_id,
            OAuthConnection.workspace_id == ctx.workspace_id,
        )
        .order_by(OAuthConnection.created_at.desc())
    )
    return [_to_connection_response(conn) for conn in rows.all()]


@router.patch(
    "/oauth-connections/{connection_id}",
    response_model=OAuthConnectionResponse,
)
async def update_oauth_connection(
    connection_id: UUID,
    payload: OAuthConnectionUpdateRequest,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> OAuthConnectionResponse:
    """Update a workspace-scoped OAuth2 connection."""
    conn = await _get_scoped_connection(
        db,
        connection_id=connection_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
    )

    effective_auth_url = (
        payload.authorization_url.strip()
        if payload.authorization_url is not None
        else conn.authorization_url
    )
    effective_token_url = (
        payload.token_url.strip()
        if payload.token_url is not None
        else conn.token_url
    )
    try:
        validated_auth_url = validate_http_url(effective_auth_url)
        validated_token_url = validate_http_url(effective_token_url)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None

    conn.authorization_url = validated_auth_url
    conn.token_url = validated_token_url

    if payload.name is not None:
        conn.name = payload.name.strip()
    if payload.scopes is not None:
        conn.scopes = [s.strip() for s in payload.scopes if s and s.strip()]
    if "client_id" in payload.model_fields_set:
        conn.client_id = (
            payload.client_id.strip()
            if payload.client_id and payload.client_id.strip()
            else None
        )

    if payload.clear_client_secret:
        conn.encrypted_client_secret = None
    elif payload.client_secret is not None:
        conn.encrypted_client_secret = (
            encrypt_secret(payload.client_secret, aad=str(ctx.tenant_id))
            if payload.client_secret
            else None
        )

    await db.flush()
    return _to_connection_response(conn)


@router.delete(
    "/oauth-connections/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_oauth_connection(
    connection_id: UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> Response:
    """Delete a workspace-scoped OAuth2 connection."""
    conn = await _get_scoped_connection(
        db,
        connection_id=connection_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
    )
    await db.delete(conn)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/oauth-connections/{connection_id}/authorize",
    response_model=OAuthAuthorizeResponse,
)
async def start_oauth_authorization(
    connection_id: UUID,
    payload: OAuthAuthorizeRequest | None = None,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> OAuthAuthorizeResponse:
    """Generate a PKCE (S256) authorization URL with a signed 10-minute state JWT."""
    conn = await _get_scoped_connection(
        db,
        connection_id=connection_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
    )

    return _start_authorization(conn, ctx, payload.return_to if payload else None)


@router.post("/google-calendar/connect", response_model=GoogleCalendarConnectResponse)
async def connect_google_calendar(
    payload: OAuthAuthorizeRequest | None = None,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> GoogleCalendarConnectResponse:
    """One-click Google Calendar connect using the platform's own Google OAuth client."""
    preset = OAUTH_PROVIDER_PRESETS["google"]
    if not preset.is_platform_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google sign-in is not configured on this server.",
        )

    rows = await db.scalars(
        select(OAuthConnection)
        .where(
            OAuthConnection.tenant_id == ctx.tenant_id,
            OAuthConnection.workspace_id == ctx.workspace_id,
        )
        .order_by(OAuthConnection.created_at.desc())
    )
    # Reuse an existing connection so repeated clicks do not pile up duplicates.
    conn = next(
        (
            row
            for row in rows.all()
            if not row.client_id and grants_google_calendar(row.provider, row.scopes or [])
        ),
        None,
    )
    if conn is None:
        conn = OAuthConnection(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            name="Google Calendar",
            provider=preset.provider,
            authorization_url=preset.authorization_url,
            token_url=preset.token_url,
            scopes=[GOOGLE_CALENDAR_READONLY_SCOPE],
            token_type="Bearer",
            status="pending",
        )
        db.add(conn)
    elif conn.status != "connected":
        conn.status = "pending"
        conn.last_error = None
    await db.flush()

    started = _start_authorization(conn, ctx, payload.return_to if payload else None)
    return GoogleCalendarConnectResponse(
        connection_id=conn.id,
        authorize_url=started.authorize_url,
        expires_in=started.expires_in,
    )


def _start_authorization(
    conn: OAuthConnection,
    ctx: TenantContext,
    return_to: str | None,
) -> OAuthAuthorizeResponse:
    """Build the provider consent URL with PKCE and a signed state for a connection."""
    try:
        validated_return_to = validate_return_to(return_to)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None

    code_verifier, code_challenge = generate_pkce_pair()
    state = create_oauth_state_token(
        connection_id=conn.id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        code_verifier=code_verifier,
        return_to=validated_return_to,
        ttl_seconds=DEFAULT_STATE_TTL_SECONDS,
    )
    redirect_uri = _build_callback_redirect_uri()

    try:
        authorize_url = build_authorization_url(
            connection=conn,
            tenant_id=ctx.tenant_id,
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=code_challenge,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None

    return OAuthAuthorizeResponse(
        authorize_url=authorize_url,
        expires_in=DEFAULT_STATE_TTL_SECONDS,
    )


@router.get("/oauth/callback")
async def oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
) -> RedirectResponse:
    """Handle OAuth2 provider callback using signed stateless state JWT + RLS context."""
    if not state:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing OAuth state parameter.",
        )

    try:
        state_data = decode_oauth_state_token(state)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None

    connection_id: UUID = state_data["connection_id"]
    tenant_id: UUID = state_data["tenant_id"]
    workspace_id: UUID = state_data["workspace_id"]
    code_verifier: str = state_data["code_verifier"]
    return_to: str = state_data["return_to"]

    session_factory = get_session_factory()
    async with session_factory() as db, db.begin():
        await set_tenant_context(db, tenant_id)
        conn = await _get_scoped_connection(
            db,
            connection_id=connection_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
        )

        if error:
            raw_error = error_description or error
            conn.status = "error"
            conn.last_error = _redact_secrets(raw_error, [code, code_verifier])[:500]
            await db.flush()
            redirect_url = _append_query_params(
                return_to,
                {"oauth_status": "error", "connection_id": str(conn.id)},
            )
            return RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)

        if not code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing authorization code.",
            )

        redirect_uri = _build_callback_redirect_uri()
        try:
            token_data = await exchange_code_for_tokens(
                connection=conn,
                tenant_id=tenant_id,
                code=code,
                redirect_uri=redirect_uri,
                code_verifier=code_verifier,
            )
        except Exception as exc:
            conn.status = "error"
            conn.last_error = _redact_secrets(str(exc), [code, code_verifier])[:500]
            await db.flush()
            redirect_url = _append_query_params(
                return_to,
                {"oauth_status": "error", "connection_id": str(conn.id)},
            )
            return RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)

        access_token = str(token_data["access_token"])
        conn.encrypted_access_token = encrypt_secret(access_token, aad=str(tenant_id))

        refresh_token = token_data.get("refresh_token")
        if isinstance(refresh_token, str) and refresh_token.strip():
            conn.encrypted_refresh_token = encrypt_secret(refresh_token, aad=str(tenant_id))

        token_type = token_data.get("token_type")
        if isinstance(token_type, str) and token_type.strip():
            conn.token_type = token_type.strip()

        expires_in = token_data.get("expires_in")
        if isinstance(expires_in, (int, float)) and expires_in > 0:
            conn.expires_at = datetime.now(UTC) + timedelta(seconds=int(expires_in))
        else:
            conn.expires_at = None

        conn.status = "connected"
        conn.last_error = None
        await db.flush()

    redirect_url = _append_query_params(
        return_to,
        {"oauth_status": "connected", "connection_id": str(connection_id)},
    )
    return RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)


@router.post(
    "/oauth-connections/{connection_id}/refresh",
    response_model=OAuthConnectionResponse,
)
async def manual_refresh_oauth_connection(
    connection_id: UUID,
    ctx: TenantContext = Depends(get_current_tenant_context),
    db: AsyncSession = Depends(get_tenant_db),
) -> OAuthConnectionResponse:
    """Manually refresh an OAuth2 connection's access token."""
    conn = await _get_scoped_connection(
        db,
        connection_id=connection_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
    )

    if not conn.encrypted_refresh_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth connection does not have a refresh token.",
        )

    old_access_token = (
        decrypt_secret(conn.encrypted_access_token, aad=str(ctx.tenant_id))
        if conn.encrypted_access_token
        else None
    )
    refresh_token = decrypt_secret(conn.encrypted_refresh_token, aad=str(ctx.tenant_id))

    try:
        token_data = await refresh_oauth_token(
            connection=conn,
            tenant_id=ctx.tenant_id,
            refresh_token=refresh_token,
        )
    except Exception as exc:
        redacted = _redact_secrets(str(exc), [old_access_token, refresh_token])[:500]
        conn.status = "expired"
        conn.last_error = redacted
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to refresh OAuth token: {redacted}",
        ) from None

    new_access_token = str(token_data["access_token"])
    conn.encrypted_access_token = encrypt_secret(new_access_token, aad=str(ctx.tenant_id))

    new_refresh_token = token_data.get("refresh_token")
    if isinstance(new_refresh_token, str) and new_refresh_token.strip():
        conn.encrypted_refresh_token = encrypt_secret(
            new_refresh_token, aad=str(ctx.tenant_id)
        )

    token_type = token_data.get("token_type")
    if isinstance(token_type, str) and token_type.strip():
        conn.token_type = token_type.strip()

    expires_in = token_data.get("expires_in")
    if isinstance(expires_in, (int, float)) and expires_in > 0:
        conn.expires_at = datetime.now(UTC) + timedelta(seconds=int(expires_in))
    else:
        conn.expires_at = None

    conn.status = "connected"
    conn.last_error = None
    await db.flush()
    return _to_connection_response(conn)
