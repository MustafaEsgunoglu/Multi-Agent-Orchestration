# Phase 2: OAuth2 + PKCE Connection Hub Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> **Chosen Execution Method (supplied by user):** Subagent-Driven Development — implementer model: **Gemini Helium (Medium)**, reviewer model: **Gemini Neon (Medium)**.

**Goal:** Add a multi-tenant, RLS-protected OAuth2 + PKCE Connection Hub with built-in provider presets (`google`, `github`, `slack`, `notion`), BYO/custom OAuth2 apps, automatic token refresh, and seamless integration across `McpServer`, `ToolNode`, and `AgentNode` (`openapi_tools`, `http_tools`) plus Studio Inspector UI.

**Architecture:** Add `OAuthConnection` (and `McpServer.oauth_connection_id`) via Alembic `0004_oauth_connections`. Implement PKCE (`S256`), signed `state` JWT, token exchange, and 60s-window auto-refresh in `backend/app/core/oauth.py`. Expose REST & callback endpoints in `backend/app/api/v1/oauth.py`, mirror optional `oauth_connection_id` 1-to-1 in Pydantic and Zod, wire `oauth_token_resolver` in `tool_runtime.py`/`executions.py`/`tasks.py`, and add `InspectorOAuthSection.tsx` in the Studio Inspector.

**Tech Stack:** Python 3.12+, FastAPI, SQLAlchemy 2.0 async, Alembic, httpx, PyJWT, cryptography (AES-256-GCM), pytest, Next.js 15, TypeScript (Strict), Zod, Zustand, Tailwind CSS.

**Spec:** `docs/superpowers/specs/2026-12-20-oauth2-connection-hub-design.md`

## Global Constraints
1. **Strict Multi-Tenant Isolation & RLS:** `oauth_connections` MUST include `tenant_id`, `workspace_id`, and PostgreSQL RLS policies via `build_rls_enable_sql("oauth_connections")`, and be added to `RLS_PROTECTED_TABLES`. Every query scopes by `(tenant_id, workspace_id)`.
2. **Zero Plaintext Secrets:** Encrypt `client_secret`, `access_token`, `refresh_token`, and PKCE `code_verifier` with `AES-256-GCM` (`aad=str(tenant_id)`). Never return plaintext secrets/tokens in API responses, never log them, and redact them from `last_error`, `step_metrics`, `context`, and exception messages.
3. **SSRF & Open-Redirect Protection:** Validate `authorization_url` and `token_url` with `validate_http_url` on create/update and before token exchange/refresh. Validate `return_to` against `cors_origins` / `oauth_frontend_return_url`.
4. **Low-RAM Constraint:** Zero new Python or Node.js dependencies; RAM footprint stays under 1 GB.
5. **Single Source of Truth & Backward Compatibility:** Mirror `oauth_connection_id` 1-to-1 between `backend/app/schemas/workflow.py` and `frontend/src/schemas/workflow.ts`, defaulting to `None`/`null`.

## Review Focus
1. Tampered, expired, or cross-tenant `state` JWT on `GET /api/v1/integrations/oauth/callback` MUST be rejected without mutating DB state; open-redirect `return_to` (e.g. `https://evil.com`) MUST be rejected or clamped to `oauth_frontend_return_url`.
2. `OAuthConnection` secrets (`client_secret`, `access_token`, `refresh_token`) MUST NEVER appear in API responses, `last_error`, `step_metrics`, `context`, or raised exception messages when token exchange/refresh or outbound tool calls fail.
3. Token refresh near expiry (`expires_at <= now + 60s`) MUST refresh once, persist rotated `encrypted_access_token` and `encrypted_refresh_token` (preserving existing refresh token if provider omits a new one), and mark `status="expired"` on refresh failure.
4. Cross-tenant or cross-workspace `oauth_connection_id` referenced by `McpServer`, `ToolNode`, or `AgentNode` MUST be rejected without leaking connection existence or tokens.
5. Malformed or non-HTTP `authorization_url` / `token_url` (e.g. `file://`, `javascript:`, private IP in production) MUST be rejected via `validate_http_url` on create/update and before token exchange/refresh.

---

### Task 1: Database Model & Alembic Migration `0004_oauth_connections`

**Files:**
- Modify: `backend/app/db/models.py`
- Create: `backend/app/db/alembic/versions/0004_oauth_connections.py`
- Modify: `backend/tests/test_api_and_rls.py`

**Interfaces:**
- Produces:
  - `OAuthConnection` model (`__tablename__ = "oauth_connections"`) listed in `RLS_PROTECTED_TABLES`.
  - `McpServer.oauth_connection_id: Mapped[UUID | None]` (nullable FK `oauth_connections.id`, `ondelete="SET NULL"`, indexed).
  - Alembic revision `0004_oauth_connections` (`down_revision = "0003_knowledge_collections_fts"`).

- [ ] **Step 1: Write failing tests in `backend/tests/test_api_and_rls.py`** verifying `oauth_connections` is in `RLS_PROTECTED_TABLES`, `OAuthConnection` columns/RLS SQL generation, `McpServer.oauth_connection_id` nullable FK, and `0004_oauth_connections` migration metadata.
- [ ] **Step 2: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_api_and_rls.py -v` and confirm failure.**
- [ ] **Step 3: Add `OAuthConnection`, `McpServer.oauth_connection_id`, and migration `0004_oauth_connections.py` (with full `upgrade()` and `downgrade()` including RLS policy).**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_api_and_rls.py -v` and confirm PASS.**
- [ ] **Step 5: Commit**
  - `git add backend/app/db/models.py backend/app/db/alembic/versions/0004_oauth_connections.py backend/tests/test_api_and_rls.py`
  - `git commit -m "feat: add oauth_connections model and migration 0004 with RLS"`

---

### Task 2: Core OAuth2 + PKCE + Auto-Refresh Engine

**Files:**
- Modify: `backend/app/core/config.py`
- Create: `backend/app/core/oauth.py`
- Create: `backend/tests/test_oauth_core.py`

**Interfaces:**
- Produces:
  - `Settings`: `oauth_callback_base_url: str = "http://localhost:8000"`, `oauth_frontend_return_url: str = "http://localhost:3000"`, and optional platform fallback fields (`oauth_google_client_id`, `oauth_google_client_secret`, `oauth_github_client_id`, `oauth_github_client_secret`, `oauth_slack_client_id`, `oauth_slack_client_secret`, `oauth_notion_client_id`, `oauth_notion_client_secret`).
  - `OAUTH_PROVIDER_PRESETS: dict[str, OAuthProviderPreset]` (`google`, `github`, `slack`, `notion`, `custom`).
  - `generate_pkce_pair() -> tuple[str, str]`
  - `validate_return_to(return_to: str | None) -> str`
  - `resolve_oauth_client_credentials(connection: OAuthConnection, tenant_id: UUID) -> tuple[str, str | None]`
  - `create_oauth_state_token(*, connection_id: UUID, tenant_id: UUID, workspace_id: UUID, code_verifier: str, return_to: str) -> str`
  - `decode_oauth_state_token(state: str) -> dict[str, Any]`
  - `build_authorization_url(...) -> str`
  - `exchange_code_for_tokens(...) -> dict[str, Any]`
  - `refresh_oauth_token(...) -> dict[str, Any]`
  - `resolve_valid_oauth_access_token(db: AsyncSession, tenant_id: UUID, workspace_id: UUID, connection_id: UUID, *, http_client: httpx.AsyncClient | None = None) -> str`

- [ ] **Step 1: Write failing tests in `backend/tests/test_oauth_core.py`** covering PKCE `S256` verification, preset lookup, `validate_return_to` open-redirect blocking, `state` JWT roundtrip + tampered/expired rejection + encrypted `code_verifier`, `validate_http_url` SSRF rejection on `authorization_url`/`token_url`, token exchange/refresh with `httpx.MockTransport`, auto-refresh within 60s window preserving old refresh token when omitted, `status="expired"` and secret redaction on refresh failure, and cross-tenant lookup denial.
- [ ] **Step 2: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_oauth_core.py -v` and confirm failure.**
- [ ] **Step 3: Implement settings in `backend/app/core/config.py` and core engine in `backend/app/core/oauth.py`.**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_oauth_core.py -v` and confirm PASS.**
- [ ] **Step 5: Commit**
  - `git add backend/app/core/config.py backend/app/core/oauth.py backend/tests/test_oauth_core.py`
  - `git commit -m "feat: add core OAuth2 PKCE and auto-refresh engine"`

---

### Task 3: OAuth2 REST API & `McpServer.oauth_connection_id` Support

**Files:**
- Create: `backend/app/api/v1/oauth.py`
- Modify: `backend/app/api/v1/router.py`
- Modify: `backend/app/api/v1/mcp.py`
- Create: `backend/tests/test_oauth_api.py`

**Interfaces:**
- Consumes: `app.core.oauth` from Task 2; `OAuthConnection`, `McpServer` from Task 1.
- Produces:
  - `GET /api/v1/integrations/oauth-presets`
  - `POST /api/v1/integrations/oauth-connections`
  - `GET /api/v1/integrations/oauth-connections`
  - `PATCH /api/v1/integrations/oauth-connections/{connection_id}`
  - `DELETE /api/v1/integrations/oauth-connections/{connection_id}`
  - `POST /api/v1/integrations/oauth-connections/{connection_id}/authorize`
  - `GET /api/v1/integrations/oauth/callback`
  - `POST /api/v1/integrations/oauth-connections/{connection_id}/refresh`
  - `McpServerCreateRequest`, `McpServerUpdateRequest`, `McpServerResponse`: optional `oauth_connection_id: UUID | None = None` validated against `(tenant_id, workspace_id)`.

- [ ] **Step 1: Write failing tests in `backend/tests/test_oauth_api.py`** covering presets listing, CRUD (verifying no plaintext secrets/tokens returned, only `has_*` booleans), SSRF URL rejection (`400`), `/authorize` returning PKCE URL, `/callback` succeeding with valid `state` (storing encrypted tokens + redirecting to `return_to?oauth_status=connected&connection_id=...`), `/callback` rejecting tampered/expired `state` (`400`) without DB mutation, `/refresh` updating tokens, and `McpServer` create/update rejecting cross-tenant/missing `oauth_connection_id` (`404`).
- [ ] **Step 2: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_oauth_api.py -v` and confirm failure.**
- [ ] **Step 3: Implement `backend/app/api/v1/oauth.py`, include router in `router.py`, and add validated `oauth_connection_id` to `mcp.py`.**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_oauth_api.py tests/test_mcp_server_update.py tests/test_mcp_stdio_security.py -v` and confirm PASS.**
- [ ] **Step 5: Commit**
  - `git add backend/app/api/v1/oauth.py backend/app/api/v1/router.py backend/app/api/v1/mcp.py backend/tests/test_oauth_api.py`
  - `git commit -m "feat: add OAuth2 REST API and McpServer oauth_connection_id"`

---

### Task 4: Canonical Schema Extension for `oauth_connection_id` (Pydantic + Zod 1-to-1)

**Files:**
- Modify: `backend/app/schemas/workflow.py`
- Modify: `frontend/src/schemas/workflow.ts`
- Modify: `backend/tests/test_workflow_schema.py`

**Interfaces:**
- Produces (1-to-1 Pydantic & Zod):
  - `AgentOpenApiToolBinding.oauth_connection_id: UUID | None = None`
  - `AgentHttpToolSpec.oauth_connection_id: UUID | None = None`
  - `ToolNodeData.oauth_connection_id: UUID | None = None`

- [ ] **Step 1: Write failing tests in `backend/tests/test_workflow_schema.py`** verifying defaults (`None`) and valid UUID acceptance across `ToolNodeData`, `AgentOpenApiToolBinding`, and `AgentHttpToolSpec`.
- [ ] **Step 2: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_workflow_schema.py -v` and confirm failure.**
- [ ] **Step 3: Add `oauth_connection_id` to `workflow.py` and `workflow.ts`.**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_workflow_schema.py -v` and `cd frontend; npx tsc --noEmit`.**
- [ ] **Step 5: Commit**
  - `git add backend/app/schemas/workflow.py frontend/src/schemas/workflow.ts backend/tests/test_workflow_schema.py`
  - `git commit -m "feat: add oauth_connection_id to canonical workflow schema"`

---

### Task 5: Tool Runtime & LangGraph/Celery OAuth2 Token Wiring

**Files:**
- Modify: `backend/app/engine/tool_runtime.py`
- Modify: `backend/app/api/v1/executions.py`
- Modify: `backend/app/workers/tasks.py`
- Create: `backend/tests/test_oauth_tool_runtime.py`

**Interfaces:**
- Consumes: `resolve_valid_oauth_access_token` from Task 2; `oauth_connection_id` from Tasks 3 & 4.
- Produces:
  - `OAuthTokenResolver = Callable[[UUID], Awaitable[str]]`
  - `build_tool_executor(..., oauth_token_resolver: OAuthTokenResolver | None = None)`
  - `DefaultAgentToolProvider(..., oauth_token_resolver: OAuthTokenResolver | None = None)`
  - `build_agent_tool_provider(..., oauth_token_resolver: OAuthTokenResolver | None = None)`

- [ ] **Step 1: Write failing tests in `backend/tests/test_oauth_tool_runtime.py`** covering `ToolNode` (`http`, `openapi`, `mcp`), `AgentNode` (`openapi_tools`, `http_tools`, `mcp_server_ids`) injecting `Bearer <token>` via `oauth_token_resolver`, `oauth_connection_id` included in OpenAPI/HTTP `source_key`, MCP header merging (`auth_headers` + OAuth2 Bearer), and secret redaction of OAuth2 access tokens on errors/non-2xx responses.
- [ ] **Step 2: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_oauth_tool_runtime.py -v` and confirm failure.**
- [ ] **Step 3: Implement `oauth_token_resolver` support and redaction in `tool_runtime.py` and wire it in `executions.py` and `tasks.py`.**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_oauth_tool_runtime.py tests/test_agent_api_tools.py tests/test_tool_runtime.py tests/test_execution_tool_wiring.py -v` and confirm PASS.**
- [ ] **Step 5: Commit**
  - `git add backend/app/engine/tool_runtime.py backend/app/api/v1/executions.py backend/app/workers/tasks.py backend/tests/test_oauth_tool_runtime.py`
  - `git commit -m "feat: wire OAuth2 token resolver across tool runtime and workers"`

---

### Task 6: Frontend OAuth2 API, Store & Inspector UI (`InspectorOAuthSection.tsx`)

**Files:**
- Modify: `frontend/src/lib/api.ts`
- Modify: `frontend/src/stores/integrationsStore.ts`
- Create: `frontend/src/components/panels/InspectorOAuthSection.tsx`
- Modify: `frontend/src/components/panels/NodeInspector.tsx`
- Modify: `frontend/src/components/panels/InspectorApiToolsSection.tsx`
- Modify: `frontend/src/components/panels/InspectorMcpSection.tsx`

**Interfaces:**
- Produces:
  - API helpers in `api.ts`: `listOAuthPresets`, `listOAuthConnections`, `createOAuthConnection`, `updateOAuthConnection`, `deleteOAuthConnection`, `authorizeOAuthConnection`, `refreshOAuthConnection`.
  - Store state/actions in `integrationsStore.ts`: `oauthPresets`, `oauthConnections`, `fetchOAuthPresets`, `fetchOAuthConnections`, `addOAuthConnection`, `patchOAuthConnection`, `removeOAuthConnection`, `startOAuthAuthorize`, `refreshOAuthConnectionToken`.
  - `<InspectorOAuthSection selectedConnectionId={string | null} onSelectConnection={(id: string | null) => void} disabled?: boolean hasToken: boolean label?: string />`

- [ ] **Step 1: Add typed OAuth2 helpers to `frontend/src/lib/api.ts` and actions to `frontend/src/stores/integrationsStore.ts`.**
- [ ] **Step 2: Create `frontend/src/components/panels/InspectorOAuthSection.tsx`** (connection selector with provider & status pill, Connect/Reconnect button opening `authorize_url` in new tab, manual Refresh button, and Quick Add OAuth2 form with preset selector, optional Client ID/Secret, scopes, and custom URLs for `provider === "custom"`).
- [ ] **Step 3: Integrate `InspectorOAuthSection` into `NodeInspector.tsx` (`ToolNode` HTTP/OpenAPI + initial OAuth fetch), `InspectorApiToolsSection.tsx` (`AgentNode` OpenAPI/HTTP), and `InspectorMcpSection.tsx` (MCP server create/edit).** Preserve `disabled={isLinked}` and `hasToken`.
- [ ] **Step 4: Run `cd frontend; npx tsc --noEmit` and confirm 0 errors.**
- [ ] **Step 5: Commit**
  - `git add frontend/src/lib/api.ts frontend/src/stores/integrationsStore.ts frontend/src/components/panels/InspectorOAuthSection.tsx frontend/src/components/panels/NodeInspector.tsx frontend/src/components/panels/InspectorApiToolsSection.tsx frontend/src/components/panels/InspectorMcpSection.tsx`
  - `git commit -m "feat: add OAuth2 connection hub UI to Studio Inspector"`
