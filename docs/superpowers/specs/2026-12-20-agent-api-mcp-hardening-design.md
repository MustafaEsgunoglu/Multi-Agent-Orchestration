# Agent API Tool Calling, ToolNode UI, MCP Handshake & `stdio` Security — Design Spec

**Date:** 2026-12-20
**Status:** Approved by user (Phase 1 of Two-Phase Plan; Approach 1 — Node-Inline Schema Binding)
**Scope:** Phase 1 covers (1) Autonomous Agent OpenAPI & HTTP tool-calling, (2) Studio `ToolNode` `static_params` editor, (3) MCP `stdio` + Streamable HTTP protocol handshake, and (4) Multi-tenant `stdio` security policy. Phase 2 (OAuth2 Connection Hub) will be authored as a separate spec & plan.

## Intent & Why
Today agents can autonomously call MCP tools, while OpenAPI and HTTP integrations are limited to deterministic `ToolNode` steps with no UI editor for `static_params`. In addition, `MCPClient` lacks full `stdio` and Streamable HTTP (`Mcp-Session-Id`) session handshakes, and `stdio` transport is unrestricted outside local development. Phase 1 closes all four gaps cleanly without introducing new database tables or heavy dependencies.

## Goals
1. **Autonomous Agent OpenAPI & HTTP Tool-Calling:** Allow `AgentNode` to bind OpenAPI 3.x/Swagger 2.x specs and custom REST endpoints alongside MCP servers so the LLM can choose and invoke them in its bounded tool-calling loop.
2. **Studio `ToolNode` `static_params` Editor:** Provide inline UI editing in `NodeInspector` for `http` (method, headers, query params, JSON body) and `openapi`/`mcp` (template-aware JSON arguments supporting `{{last_output}}`, `{{input.*}}`, `{{context.*}}`).
3. **MCP Protocol Handshake (`stdio` + Streamable HTTP):** Perform `initialize` → `notifications/initialized` → target RPC with JSON-RPC `id` matching for `stdio`, and `initialize` + `Mcp-Session-Id` propagation for Streamable HTTP while preserving legacy SSE fallback (`400`/`404`/`405`).
4. **Multi-Tenant `stdio` Security Policy:** Disable `stdio` transport outside `development`/`test` by default (`allow_stdio_mcp = False`), reject shell injection metacharacters, and enforce an optional binary basename allowlist (`allowed_stdio_commands`) at both API registration/update and runtime execution.

## Non-Goals
- OAuth2 authorization/PKCE flows and token refresh (deferred to Phase 2).
- New database tables or Alembic migrations.
- New heavy Python or Node.js dependencies (RAM footprint MUST remain under 1 GB).

## Approaches Considered
- **Approach 1 (Selected — Node-Inline Schema Binding):** Add optional `openapi_tools` and `http_tools` fields to `AgentNodeData` in `workflow.py` and `workflow.ts`, reusing the existing AES-256-GCM `ApiKey` vault and `NodePool` for sharing reusable agent configs. No migration required, fast to test end-to-end, and easy to extend with optional `oauth_connection_id` in Phase 2.
- **Approach 2 (Rejected for Phase 1 — Workspace-Level `api_integrations` Table):** Introduce a new RLS-protected table, Alembic migration, CRUD APIs, and Zustand store. Adds substantial surface area and migration risk for Phase 1.

## Security & Architectural Guardrails
1. **Strict Multi-Tenant Isolation:** Every `McpServer` and `ApiKey` query MUST filter by `tenant_id` and `workspace_id` inside the tenant-scoped DB session.
2. **Zero Plaintext Secrets:** Decrypt `ApiKey` and `McpServer.encrypted_auth_headers` via `decrypt_secret(..., aad=str(tenant_id))` only in memory immediately before each outbound request. Never log decrypted secrets or include them in `step_metrics`, `context`, or error responses.
3. **SSRF Protection:** Validate every OpenAPI/HTTP target URL via `validate_http_url` (`http`/`https` only; `localhost` and private/link-local IPs allowed only in `development`/`test`).
4. **Multi-Tenant `stdio` Policy:** `validate_stdio_command(command: str) -> list[str]` rejects empty commands and shell operators (`;`, `&&`, `||`, `|`, `` ` ``, `$(`), denies `stdio` outside `development`/`test` unless `allow_stdio_mcp=True`, and enforces `allowed_stdio_commands` binary basenames when configured. Enforced at both `POST`/`PATCH /integrations/mcp-servers` (HTTP `400`) and `MCPClient._rpc_stdio` (`ValueError`).
5. **Single Source of Truth:** Canonical `WorkflowDefinition` stays 1-to-1 mirrored between `backend/app/schemas/workflow.py` and `frontend/src/schemas/workflow.ts`.
6. **Backward Compatibility:** New `AgentNodeData` fields default to `[]`. Existing mock `AgentToolProvider` (implementing only `list_tools`) and `FakeLLMClient` tests continue to pass untouched.

## Components

### 1. Canonical Schema (`backend/app/schemas/workflow.py` & `frontend/src/schemas/workflow.ts`)
Add two optional lists to `AgentNodeData`:
- `openapi_tools: list[AgentOpenApiToolBinding] = []`:
  - `spec_url: str`
  - `auth_api_key_id: UUID | None = None`
  - `auth_header_name: str = "Authorization"`
  - `auth_scheme: Literal["bearer", "raw", "none"] = "bearer"`
  - `allowed_operations: list[str] = []` (empty = allow all operations)
- `http_tools: list[AgentHttpToolSpec] = []`:
  - `name: str` (`^[a-zA-Z0-9_-]{1,64}$`)
  - `description: str`
  - `method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"`
  - `url: str`
  - `headers: dict[str, str] = {}`
  - `auth_api_key_id: UUID | None = None`
  - `auth_header_name: str = "Authorization"`
  - `auth_scheme: Literal["bearer", "raw", "none"] = "bearer"`
  - `parameters_schema: dict[str, Any] = {"type": "object", "properties": {}}`

### 2. Multi-Tenant `stdio` Policy & MCP Handshake (`backend/app/core/config.py`, `backend/app/engine/mcp_client.py`, `backend/app/api/v1/mcp.py`)
- Add `allow_stdio_mcp: bool = False` and `allowed_stdio_commands: list[str] = Field(default_factory=list)` to `Settings`.
- Add `validate_stdio_command(command: str) -> list[str]` in `mcp_client.py` and enforce it in `mcp.py` (register/update endpoints returning HTTP `400`) and `MCPClient._rpc_stdio`.
- Update `_rpc_stdio` to run a single-subprocess session: `initialize` (`protocolVersion: "2024-11-05"`) → read ID-matched response → send `notifications/initialized` → send target RPC (`tools/list` / `tools/call`) → read ID-matched response (ignoring non-JSON log lines and notifications) → close `stdin` and terminate cleanly on timeout.
- Update `_rpc_sse` to POST `initialize`, capture `Mcp-Session-Id` response header if present, send `notifications/initialized` with `Mcp-Session-Id`, then POST the target RPC with `Mcp-Session-Id`. Fall back to `_rpc_legacy_sse` on HTTP `400`/`404`/`405`.

### 3. Unified Agent Tool Runtime (`backend/app/engine/tool_runtime.py`, `backend/app/engine/nodes.py`, `backend/app/api/v1/executions.py`, `backend/app/workers/tasks.py`)
- Extend `DefaultAgentToolProvider` and `build_agent_tool_provider` with optional `api_key_resolver: ApiKeyResolver | None = None`.
- Keep existing `list_tools(mcp_server_ids, allowed_tool_names)` signature intact; add `list_agent_tools(mcp_server_ids, allowed_tool_names=None, openapi_tools=None, http_tools=None) -> list[DynamicToolSpec]`.
- Handle duplicate tool names across MCP, OpenAPI, and HTTP deterministically without silently overwriting auth bindings.
- Route `call_tool(tool_name, arguments)` by source kind (`mcp`, `openapi` via `invoke_openapi_tool`, or `http` with `validate_http_url`, `{param}` path substitution, query params for `GET`/`DELETE`, JSON body for `POST`/`PUT`/`PATCH`, and on-demand decrypted auth headers).
- In `build_agent_node`, call `list_agent_tools` only when `openapi_tools` or `http_tools` is non-empty, preserving compatibility with mock `AgentToolProvider` objects.

### 4. Frontend Studio Inspector (`frontend/src/components/panels/`)
- **`InspectorToolParamsSection.tsx`:** Focused editor inside `ToolNode` Inspector for `http` (method select, headers/query key-value editors, JSON body editor) and `openapi`/`mcp` (validated JSON `static_params` editor with `{{last_output}}`, `{{input.*}}`, `{{context.*}}` hints). Respects `disabled={isLinked}` for `NodePool`-linked nodes and guards against corrupting Zustand state on malformed JSON.
- **`InspectorApiToolsSection.tsx`:** Focused editor inside `AgentNode` Inspector for managing `openapi_tools` (spec URL, "Preview Operations" button, operation toggles, `InspectorKeySection`, header/scheme) and `http_tools` (name, description, method, URL, auth key, validated `parameters_schema` JSON). Respects `disabled={isLinked}`.
