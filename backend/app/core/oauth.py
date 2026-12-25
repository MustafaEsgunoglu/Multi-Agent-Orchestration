"""Core OAuth2 + PKCE (S256) + signed state JWT + auto-refresh engine.

Security guarantees:
- PKCE code_challenge uses S256 with URL-safe base64 (no padding).
- State JWT embeds an AES-256-GCM encrypted code_verifier (aad=tenant_id) with a 10-min TTL.
- authorization_url and token_url are validated via validate_http_url (SSRF protection).
- return_to is validated against oauth_frontend_return_url and cors_origins (no open redirects).
- All client secrets, codes, verifiers, and tokens are redacted from errors and last_error.
- Auto-refresh executes strictly within a (tenant_id, workspace_id)-scoped query.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

import httpx
import jwt
from jwt.exceptions import InvalidTokenError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import CryptoError, decrypt_secret, encrypt_secret
from app.db.models import OAuthConnection
from app.engine.mcp_client import validate_http_url

OAUTH_STATE_PURPOSE = "oauth_state"
TOKEN_REFRESH_BUFFER_SECONDS = 60
DEFAULT_STATE_TTL_SECONDS = 600

GOOGLE_CALENDAR_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
# Any of these scopes is enough to list calendar events.
GOOGLE_CALENDAR_SCOPES = frozenset(
    {
        GOOGLE_CALENDAR_READONLY_SCOPE,
        "https://www.googleapis.com/auth/calendar",
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/calendar.events.readonly",
    }
)


def grants_google_calendar(provider: str, scopes: Iterable[str]) -> bool:
    """Return True when a connection's provider and scopes allow reading Google Calendar."""
    return provider.strip().lower() == "google" and not GOOGLE_CALENDAR_SCOPES.isdisjoint(scopes)


@dataclass(frozen=True, slots=True)
class OAuthProviderPreset:
    """Built-in OAuth2 provider configuration preset."""

    provider: str
    label: str
    authorization_url: str
    token_url: str
    default_scopes: tuple[str, ...] = ()
    extra_auth_params: dict[str, str] = field(default_factory=dict)

    def is_platform_configured(self) -> bool:
        """Return True when platform-level fallback credentials exist in Settings."""
        if self.provider == "custom":
            return False
        settings = get_settings()
        client_id = getattr(settings, f"oauth_{self.provider}_client_id", None)
        return bool(client_id and str(client_id).strip())


OAUTH_PROVIDER_PRESETS: dict[str, OAuthProviderPreset] = {
    "google": OAuthProviderPreset(
        provider="google",
        label="Google",
        authorization_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        default_scopes=("openid", "email", "profile"),
        extra_auth_params={"access_type": "offline", "prompt": "consent"},
    ),
    "github": OAuthProviderPreset(
        provider="github",
        label="GitHub",
        authorization_url="https://github.com/login/oauth/authorize",
        token_url="https://github.com/login/oauth/access_token",
        default_scopes=("read:user", "repo"),
    ),
    "slack": OAuthProviderPreset(
        provider="slack",
        label="Slack",
        authorization_url="https://slack.com/oauth/v2/authorize",
        token_url="https://slack.com/api/oauth.v2.access",
        default_scopes=("chat:write", "channels:read"),
    ),
    "notion": OAuthProviderPreset(
        provider="notion",
        label="Notion",
        authorization_url="https://api.notion.com/v1/oauth/authorize",
        token_url="https://api.notion.com/v1/oauth/token",
        default_scopes=(),
        extra_auth_params={"owner": "user"},
    ),
    "custom": OAuthProviderPreset(
        provider="custom",
        label="Custom OAuth2",
        authorization_url="",
        token_url="",
        default_scopes=(),
    ),
}


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _redact_secrets(text: str, values: Iterable[str | None]) -> str:
    redacted = text
    for val in values:
        if val and len(val) >= 3:
            redacted = redacted.replace(val, "[REDACTED]")
    return redacted


def _origin_of(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url.strip())
    if parts.username is not None or parts.password is not None:
        return None
    if parts.scheme.lower() in ("http", "https") and parts.netloc:
        return (parts.scheme.lower(), parts.netloc.lower())
    return None


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a PKCE (code_verifier, code_challenge) pair using S256."""
    code_verifier = (
        base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode("ascii")
    )
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return code_verifier, code_challenge


def validate_return_to(return_to: str | None) -> str:
    """Allow only return URLs matching oauth_frontend_return_url or cors_origins."""
    settings = get_settings()
    if return_to is None or not return_to.strip():
        return settings.oauth_frontend_return_url

    cleaned = return_to.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise ValueError("Invalid return_to URL.")
    origin = _origin_of(cleaned)
    if origin is None:
        raise ValueError("Invalid return_to URL.")

    allowed_origins: set[tuple[str, str]] = set()
    for candidate in (settings.oauth_frontend_return_url, *settings.cors_origins):
        if candidate:
            cand_origin = _origin_of(candidate)
            if cand_origin is not None:
                allowed_origins.add(cand_origin)

    if origin not in allowed_origins:
        raise ValueError("return_to origin is not allowed.")
    return cleaned


def resolve_oauth_client_credentials(
    connection: OAuthConnection,
    tenant_id: UUID,
) -> tuple[str, str | None]:
    """Resolve (client_id, client_secret) from connection or platform Settings fallback."""
    if connection.client_id and connection.client_id.strip():
        client_secret = (
            decrypt_secret(connection.encrypted_client_secret, aad=str(tenant_id))
            if connection.encrypted_client_secret
            else None
        )
        return connection.client_id.strip(), client_secret

    provider = connection.provider.strip().lower()
    if provider in ("google", "github", "slack", "notion"):
        settings = get_settings()
        platform_client_id = getattr(settings, f"oauth_{provider}_client_id", None)
        platform_client_secret = getattr(settings, f"oauth_{provider}_client_secret", None)
        if platform_client_id and str(platform_client_id).strip():
            return str(platform_client_id).strip(), platform_client_secret

    raise ValueError(f"No OAuth2 client_id configured for provider '{connection.provider}'.")


def create_oauth_state_token(
    *,
    connection_id: UUID,
    tenant_id: UUID,
    workspace_id: UUID,
    code_verifier: str,
    return_to: str,
    ttl_seconds: int = DEFAULT_STATE_TTL_SECONDS,
) -> str:
    """Create a short-lived HS256 JWT containing an AES-256-GCM encrypted PKCE verifier."""
    settings = get_settings()
    validated_return_to = validate_return_to(return_to)
    encrypted_verifier = encrypt_secret(code_verifier, aad=str(tenant_id))
    now = datetime.now(UTC)
    expire = now + timedelta(seconds=ttl_seconds)
    payload = {
        "purpose": OAUTH_STATE_PURPOSE,
        "connection_id": str(connection_id),
        "tenant_id": str(tenant_id),
        "workspace_id": str(workspace_id),
        "code_verifier": encrypted_verifier,
        "return_to": validated_return_to,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_oauth_state_token(state: str) -> dict[str, Any]:
    """Verify signed OAuth state JWT, decrypt PKCE verifier, and re-validate return_to."""
    settings = get_settings()
    try:
        decoded = jwt.decode(
            state,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={
                "require": [
                    "purpose",
                    "connection_id",
                    "tenant_id",
                    "workspace_id",
                    "code_verifier",
                    "return_to",
                    "exp",
                    "iat",
                ]
            },
        )
        if decoded.get("purpose") != OAUTH_STATE_PURPOSE:
            raise ValueError("Invalid OAuth state token purpose.")
        tenant_id = UUID(str(decoded["tenant_id"]))
        connection_id = UUID(str(decoded["connection_id"]))
        workspace_id = UUID(str(decoded["workspace_id"]))
        code_verifier = decrypt_secret(str(decoded["code_verifier"]), aad=str(tenant_id))
        return_to = validate_return_to(str(decoded["return_to"]))
    except (InvalidTokenError, CryptoError, ValueError) as exc:
        raise ValueError("Invalid or expired OAuth state token.") from exc

    return {
        "connection_id": connection_id,
        "tenant_id": tenant_id,
        "workspace_id": workspace_id,
        "code_verifier": code_verifier,
        "return_to": return_to,
    }


def build_authorization_url(
    *,
    connection: OAuthConnection,
    tenant_id: UUID,
    redirect_uri: str,
    state: str,
    code_challenge: str,
) -> str:
    """Build a validated OAuth2 authorization URL with PKCE S256 parameters."""
    validated_auth_url = validate_http_url(connection.authorization_url)
    client_id, _ = resolve_oauth_client_credentials(connection, tenant_id)

    parts = urlsplit(validated_auth_url)
    query_params: dict[str, str] = dict(parse_qsl(parts.query, keep_blank_values=True))
    query_params.update(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )

    if connection.scopes:
        scope_str = " ".join(s.strip() for s in connection.scopes if s and s.strip())
        if scope_str:
            query_params["scope"] = scope_str

    preset = OAUTH_PROVIDER_PRESETS.get(connection.provider.strip().lower())
    if preset and preset.extra_auth_params:
        for key, value in preset.extra_auth_params.items():
            query_params.setdefault(key, value)

    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query_params), parts.fragment)
    )


async def _post_token_request(
    *,
    connection: OAuthConnection,
    tenant_id: UUID,
    form_data: dict[str, str],
    secret_values: list[str | None],
    http_client: httpx.AsyncClient | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    validated_token_url = validate_http_url(connection.token_url)
    client_id, client_secret = resolve_oauth_client_credentials(connection, tenant_id)
    secrets_to_redact = [*secret_values, client_secret]

    data = dict(form_data)
    headers = {"Accept": "application/json"}
    auth: tuple[str, str] | None = None

    if connection.provider.strip().lower() == "notion" and client_secret:
        auth = (client_id, client_secret)
        basic_b64 = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
        secrets_to_redact.append(basic_b64)
    else:
        data["client_id"] = client_id
        if client_secret:
            data["client_secret"] = client_secret

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=timeout)
    try:
        response = await client.post(
            validated_token_url,
            data=data,
            headers=headers,
            auth=auth,
        )
    except httpx.HTTPError as exc:
        redacted = _redact_secrets(str(exc), secrets_to_redact)
        raise RuntimeError(f"OAuth token endpoint request failed: {redacted}") from None
    finally:
        if owns_client:
            await client.aclose()

    if not response.is_success:
        redacted_body = _redact_secrets(response.text[:400], secrets_to_redact)
        raise RuntimeError(
            f"OAuth token endpoint returned HTTP {response.status_code}: {redacted_body}"
        )

    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError("OAuth token endpoint returned non-JSON response.") from None

    if not isinstance(payload, dict):
        raise RuntimeError("OAuth token endpoint returned unexpected JSON payload.")

    if payload.get("ok") is False or (payload.get("error") and not payload.get("access_token")):
        raw_err = str(payload.get("error_description") or payload.get("error") or "token_error")
        redacted_err = _redact_secrets(raw_err, secrets_to_redact)
        raise RuntimeError(f"OAuth token error: {redacted_err}")

    if not payload.get("access_token"):
        raise RuntimeError("OAuth token response did not include access_token.")

    return payload


async def exchange_code_for_tokens(
    *,
    connection: OAuthConnection,
    tenant_id: UUID,
    code: str,
    redirect_uri: str,
    code_verifier: str,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Exchange an authorization code and PKCE verifier for OAuth2 tokens."""
    return await _post_token_request(
        connection=connection,
        tenant_id=tenant_id,
        form_data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        },
        secret_values=[code, code_verifier],
        http_client=http_client,
    )


async def refresh_oauth_token(
    *,
    connection: OAuthConnection,
    tenant_id: UUID,
    refresh_token: str,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Refresh an OAuth2 access token using a refresh_token grant."""
    return await _post_token_request(
        connection=connection,
        tenant_id=tenant_id,
        form_data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        secret_values=[refresh_token],
        http_client=http_client,
    )


async def resolve_valid_oauth_access_token(
    db: AsyncSession,
    tenant_id: UUID,
    workspace_id: UUID,
    connection_id: UUID,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Return a valid plaintext access token, auto-refreshing if expiring within 60 seconds."""
    stmt = select(OAuthConnection).where(
        OAuthConnection.id == connection_id,
        OAuthConnection.tenant_id == tenant_id,
        OAuthConnection.workspace_id == workspace_id,
    )
    result = await db.execute(stmt)
    connection = result.scalar_one_or_none()
    if connection is None:
        raise ValueError("OAuth connection not found.")

    if not connection.encrypted_access_token:
        raise ValueError("OAuth connection does not have an access token.")

    access_token = decrypt_secret(connection.encrypted_access_token, aad=str(tenant_id))

    if connection.expires_at is None:
        return access_token

    now = datetime.now(UTC)
    if _ensure_utc(connection.expires_at) > now + timedelta(seconds=TOKEN_REFRESH_BUFFER_SECONDS):
        return access_token

    if not connection.encrypted_refresh_token:
        connection.status = "expired"
        connection.last_error = "Access token expired and no refresh token is stored."
        await db.flush()
        raise ValueError("OAuth access token expired and no refresh token is available.")

    refresh_token = decrypt_secret(connection.encrypted_refresh_token, aad=str(tenant_id))
    try:
        token_data = await refresh_oauth_token(
            connection=connection,
            tenant_id=tenant_id,
            refresh_token=refresh_token,
            http_client=http_client,
        )
    except Exception as exc:
        connection.status = "expired"
        redacted = _redact_secrets(str(exc), [access_token, refresh_token])
        connection.last_error = redacted[:500]
        await db.flush()
        raise RuntimeError(f"Failed to refresh OAuth token: {redacted}") from None

    new_access_token = str(token_data["access_token"])
    connection.encrypted_access_token = encrypt_secret(new_access_token, aad=str(tenant_id))

    new_refresh_token = token_data.get("refresh_token")
    if isinstance(new_refresh_token, str) and new_refresh_token.strip():
        connection.encrypted_refresh_token = encrypt_secret(
            new_refresh_token, aad=str(tenant_id)
        )

    token_type = token_data.get("token_type")
    if isinstance(token_type, str) and token_type.strip():
        connection.token_type = token_type.strip()

    expires_in = token_data.get("expires_in")
    if isinstance(expires_in, (int, float)) and expires_in > 0:
        connection.expires_at = datetime.now(UTC) + timedelta(seconds=int(expires_in))
    else:
        connection.expires_at = None

    connection.status = "connected"
    connection.last_error = None
    await db.flush()
    return new_access_token
