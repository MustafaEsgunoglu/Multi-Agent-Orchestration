# OAuth2 + PKCE Connection Hub — Design Spec

**Date:** 2026-12-20
**Status:** Approved by user (Phase 2 — Approach A: Generic OAuth2 + PKCE Connection Hub with Provider Presets + BYO OAuth App)

## Intent & Why
Enterprise multi-agent workflows need one-click OAuth2 authorization (with automatic token refresh) for SaaS applications such as Google, GitHub, Slack, Notion, and custom OAuth2 APIs. Today integrations only support static API keys / bearer tokens. Phase 2 introduces a lightweight, multi-tenant, RLS-protected OAuth2 + PKCE Connection Hub directly inside FastAPI + PostgreSQL using existing dependencies (`httpx`, `AES-256-GCM`, `PyJWT`).

## Goals
1. **Multi-Tenant OAuth2 Connection Pool:** Add an RLS-protected `oauth_connections` table (Alembic migration `0004`) storing encrypted client secrets, access tokens, and refresh tokens.
2. **Provider Presets + BYO/Custom OAuth2:** Ship built-in presets for `google`, `github`, `slack`, `notion` (with optional `.env` platform-level fallback credentials) plus `custom` for any standard OAuth2 authorization-code API.
3. **PKCE (`S256`) + Auto-Refresh:** Use a stateless signed 10-minute `state` JWT (embedding encrypted `code_verifier` and validated `return_to`), perform code exchange on callback, and auto-refresh tokens when `expires_at` is within 60 seconds.
4. **Unified Tool Integration:** Add optional `oauth_connection_id` across `McpServer`, `ToolNodeData`, `AgentOpenApiToolBinding`, and `AgentHttpToolSpec`, with Studio Inspector selection and one-click connect/reconnect.

## Non-Goals
- Deploying an external OAuth proxy/broker service (e.g., Nango, Composio).
- Adding new heavy Python or Node.js dependencies (RAM footprint MUST remain under 1 GB).
- SAML / OIDC SSO user login (OAuth2 is strictly for outbound tool/application integrations).

## Approaches Considered
- **Approach A (Selected — Generic OAuth2 + PKCE Hub with Presets + BYO/Custom):** Supports both popular one-click presets (`google`, `github`, `slack`, `notion`) and customer-supplied/custom OAuth2 apps using one unified RLS table and zero new dependencies.
- **Approach B (Rejected — Platform-Level Fixed Providers Only):** Simpler form, but blocks enterprise customers from connecting custom OAuth2 APIs and forces platform-wide app verification for every provider.

## Security & Architectural Guardrails
1. **Strict Multi-Tenant Isolation & RLS:** `oauth_connections` MUST include `tenant_id`, `workspace_id`, and PostgreSQL RLS policies via `build_rls_enable_sql("oauth_connections")`, and be listed in `RLS_PROTECTED_TABLES`. Every query scopes by `(tenant_id, workspace_id)`.
2. **Zero Plaintext Secrets:** Encrypt `client_secret`, `access_token`, `refresh_token`, and PKCE `code_verifier` (inside `state` JWT) using `AES-256-GCM` with `aad=str(tenant_id)`. Never return plaintext secrets/tokens in API responses, never log them, and redact them from `last_error`, `step_metrics`, `context`, and exception messages.
3. **SSRF & Open-Redirect Protection:** Validate `authorization_url` and `token_url` via `validate_http_url` on create/update and before token exchange/refresh. Validate `return_to` against `cors_origins` / `oauth_frontend_return_url` to prevent open redirects.
4. **Signed Stateless Callback `state`:** `GET /api/v1/integrations/oauth/callback` MUST verify the signed 10-minute `state` JWT, set tenant RLS context via `set_tenant_context`, and reject tampered, expired, or mismatched states without mutating DB state.
5. **Single Source of Truth:** Mirror `oauth_connection_id` 1-to-1 between `backend/app/schemas/workflow.py` and `frontend/src/schemas/workflow.ts`.
6. **Low-RAM Constraint:** Zero new dependencies in `backend/pyproject.toml` or `frontend/package.json`.

## Components

### 1. Database & Alembic (`backend/app/db/models.py`, `backend/app/db/alembic/versions/0004_oauth_connections.py`)
- **`OAuthConnection` (`oauth_connections`, added to `RLS_PROTECTED_TABLES`):**
  - `id`, `tenant_id`, `workspace_id`, `created_at`, `updated_at` (via `TenantScopedMixin`)
  - `name` (`String(120)`), `provider` (`String(32)`: `google | github | slack | notion | custom`)
  - `authorization_url` (`Text`), `token_url` (`Text`), `scopes` (`JSONB`, default `[]`)
  - `client_id` (`String(255)`, nullable — falls back to `.env` platform credential when null)
  - `encrypted_client_secret` (`Text`, nullable)
  - `encrypted_access_token` (`Text`, nullable)
  - `encrypted_refresh_token` (`Text`, nullable)
  - `token_type` (`String(32)`, default `"Bearer"`)
  - `expires_at` (`DateTime(timezone=True)`, nullable)
  - `status` (`String(32)`, default `"pending"`: `pending | connected | expired | error`)
  - `last_error` (`Text`, nullable — redacted)
- **`McpServer` (`mcp_servers`):**
  - Nullable FK `oauth_connection_id` → `oauth_connections.id` (`ON DELETE SET NULL`, indexed).

### 2. Core OAuth2 + PKCE Engine (`backend/app/core/config.py`, `backend/app/core/oauth.py`)
- Add settings: `oauth_callback_base_url`, `oauth_frontend_return_url`, and optional platform fallback credentials (`oauth_google_client_id`/`secret`, `oauth_github_client_id`/`secret`, `oauth_slack_client_id`/`secret`, `oauth_notion_client_id`/`secret`).
- `OAUTH_PROVIDER_PRESETS`: `google` (`access_type=offline`, `prompt=consent`), `github`, `slack`, `notion`, `custom`.
- `generate_pkce_pair() -> tuple[str, str]` (`S256`).
- `validate_return_to(return_to: str | None) -> str` (allows only configured frontend origin / `oauth_frontend_return_url`).
- `create_oauth_state_token(...)` / `decode_oauth_state_token(...)` (10-min TTL HS256 JWT with encrypted `code_verifier`).
- `build_authorization_url(...)`, `exchange_code_for_tokens(...)`, `refresh_oauth_token(...)`.
- `resolve_valid_oauth_access_token(db, tenant_id, workspace_id, connection_id, *, http_client=None) -> str`:
  - Scoped lookup by `(id, tenant_id, workspace_id)`.
  - Decrypts `access_token`; if `expires_at <= now + 60s` and refresh token exists, refreshes once, persists rotated encrypted access token and refresh token (preserving existing refresh token if provider omits a new one), updates `expires_at`/`status="connected"`; on failure sets `status="expired"` (or `"error"`), persists redacted `last_error`, and raises without leaking secrets.

### 3. OAuth2 REST API (`backend/app/api/v1/oauth.py`, `router.py`, `mcp.py`)
- `GET /api/v1/integrations/oauth-presets`
- `POST / GET / PATCH / DELETE /api/v1/integrations/oauth-connections[/{id}]` (returns only `has_client_secret`, `has_access_token`, `has_refresh_token` flags — never plaintext).
- `POST /api/v1/integrations/oauth-connections/{id}/authorize` → `{"authorize_url": ..., "expires_in": 600}`.
- `GET /api/v1/integrations/oauth/callback` → verifies signed `state`, calls `set_tenant_context`, exchanges code, stores encrypted tokens, redirects to `return_to` with `?oauth_status=connected&connection_id=...` (or `oauth_status=error`).
- `POST /api/v1/integrations/oauth-connections/{id}/refresh` → triggers manual token refresh and returns sanitized connection response.
- `McpServer` create/update/response extended with optional `oauth_connection_id` (validated to belong to same `tenant_id` and `workspace_id`).

### 4. Canonical Schema & Tool Runtime (`workflow.py`, `workflow.ts`, `tool_runtime.py`, `executions.py`, `tasks.py`)
- Add `oauth_connection_id: UUID | None = None` (Zod: `z.string().uuid().nullable().optional()`) to `ToolNodeData`, `AgentOpenApiToolBinding`, and `AgentHttpToolSpec`.
- Inject `oauth_token_resolver: OAuthTokenResolver | None = None` into `build_tool_executor` and `build_agent_tool_provider`.
- When `oauth_connection_id` is present on a tool/binding/MCP server, resolve a valid `Bearer <access_token>` on demand immediately before the outbound request (taking precedence over missing API keys; for MCP servers merging with decrypted `auth_headers` where OAuth header is injected cleanly).
- Include resolved OAuth2 tokens in secret redaction across errors and non-2xx responses.

### 5. Frontend Studio UI (`api.ts`, `integrationsStore.ts`, `InspectorOAuthSection.tsx`, `NodeInspector.tsx`, `InspectorApiToolsSection.tsx`, `InspectorMcpSection.tsx`)
- Add typed OAuth2 API functions in `frontend/src/lib/api.ts` and Zustand state/actions in `frontend/src/stores/integrationsStore.ts`.
- Create `frontend/src/components/panels/InspectorOAuthSection.tsx`: workspace OAuth2 connection selector with provider badge & status pill (`Connected ✓` / `Pending` / `Expired` / `Error`), Connect/Reconnect button (opens `authorize_url` in new tab), Refresh button, and Quick Add OAuth2 form (preset selector, name, optional Client ID/Secret, scopes, custom URLs when `provider === "custom"`).
- Integrate into `NodeInspector.tsx` (`ToolNode` HTTP/OpenAPI), `InspectorApiToolsSection.tsx` (`AgentNode` OpenAPI/HTTP), and `InspectorMcpSection.tsx` (MCP server create/edit). Respect `disabled={isLinked}` and `hasToken`.
