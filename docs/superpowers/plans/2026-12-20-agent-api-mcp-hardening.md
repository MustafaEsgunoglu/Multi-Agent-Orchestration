# Phase 1: Agent API Tool Calling, ToolNode UI, MCP Handshake & `stdio` Security Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> **Chosen Execution Method (supplied by user):** Subagent-Driven Development — implementer model: **Gemini Helium (Medium)**, reviewer model: **Gemini Neon (Medium)**.

**Goal:** Enable autonomous OpenAPI/HTTP tool-calling on `AgentNode`, add a Studio `ToolNode` `static_params` editor, complete MCP `stdio` and Streamable HTTP (`Mcp-Session-Id`) protocol handshakes, and enforce multi-tenant `stdio` security policy.

**Architecture:** Extend `config.py`, `mcp_client.py`, and `api/v1/mcp.py` with `stdio` command validation and full MCP session handshakes. Mirror new `openapi_tools` and `http_tools` fields 1-to-1 across Pydantic (`workflow.py`) and Zod (`workflow.ts`), unify MCP/OpenAPI/HTTP tool dispatch inside `DefaultAgentToolProvider` (`tool_runtime.py`) and wire `api_key_resolver` in `executions.py` and `tasks.py`, then add two focused Inspector components (`InspectorToolParamsSection.tsx` and `InspectorApiToolsSection.tsx`).

**Tech Stack:** Python 3.12+, FastAPI, SQLAlchemy 2.0 async, httpx, Pydantic v2, pytest, Next.js 15, TypeScript (Strict), Zod, Zustand, Tailwind CSS.

**Spec:** `docs/superpowers/specs/2026-12-20-agent-api-mcp-hardening-design.md`

## Global Constraints
1. **Strict Multi-Tenant Isolation:** Every `McpServer` and `ApiKey` query MUST filter by `tenant_id` and `workspace_id` inside the tenant-scoped DB session.
2. **Zero Plaintext Secrets:** Decrypt `ApiKey` and `McpServer.encrypted_auth_headers` via `decrypt_secret(..., aad=str(tenant_id))` only in memory immediately before execution. NEVER log decrypted secrets or include them in `step_metrics`, `context`, or error responses.
3. **Low-RAM Constraint:** Zero new Python or Node.js dependencies; RAM footprint stays under 1 GB.
4. **SSRF & `stdio` Safety:** Validate all OpenAPI/HTTP URLs via `validate_http_url`. Reject `stdio` shell metacharacters, disable `stdio` outside `development`/`test` unless `allow_stdio_mcp=True`, and enforce `allowed_stdio_commands` binary basenames when configured.
5. **Single Source of Truth & Backward Compatibility:** Mirror `WorkflowDefinition` 1-to-1 between `backend/app/schemas/workflow.py` and `frontend/src/schemas/workflow.ts`. New `AgentNodeData` lists default to `[]`, and existing mock `AgentToolProvider` / `FakeLLMClient` tests remain untouched.

## Review Focus
1. `stdio` command injection attempts (`npx foo; rm -rf /`, `python -c "x" && id`) and `app_env="production"` with `allow_stdio_mcp=False` MUST be rejected at both `POST`/`PATCH /integrations/mcp-servers` (HTTP `400`) and `MCPClient._rpc_stdio` (`ValueError`).
2. `stdio` MCP servers emitting non-JSON log lines or notifications before the JSON-RPC response MUST NOT break `_rpc_stdio`; `_rpc_stdio` must match the response by JSON-RPC `id` after `initialize` + `notifications/initialized`.
3. Streamable HTTP MCP servers requiring `Mcp-Session-Id` from `initialize` MUST receive that header on `notifications/initialized` and target RPC, while legacy SSE servers returning `400`/`404`/`405` on `initialize` MUST still fall back to `_rpc_legacy_sse`.
4. Duplicate tool names across MCP + OpenAPI + HTTP on the same `AgentNode` MUST NOT silently overwrite auth bindings or crash; deterministic disambiguation or collision guard is required, and `ApiKey` secrets MUST NEVER appear in tool error outputs or `step_metrics`.
5. Malformed JSON typed into `InspectorToolParamsSection` or `InspectorApiToolsSection` MUST display an inline validation error without corrupting valid `static_params` / `parameters_schema` in Zustand workflow state.

---

### Task 1: Multi-Tenant `stdio` Security Policy & API Enforcement

**Files:**
- Modify: `backend/app/core/config.py`
- Modify: `backend/app/engine/mcp_client.py`
- Modify: `backend/app/api/v1/mcp.py`
- Create: `backend/tests/test_mcp_stdio_security.py`

**Interfaces:**
- Produces:
  - `Settings.allow_stdio_mcp: bool = False`
  - `Settings.allowed_stdio_commands: list[str] = Field(default_factory=list)`
  - `validate_stdio_command(command: str) -> list[str]` in `app.engine.mcp_client`

- [ ] **Step 1: Write failing tests in `backend/tests/test_mcp_stdio_security.py`**
  - Cover empty command rejection, shell metacharacter rejection (`;`, `&&`, `||`, `|`, `` ` ``, `$(`), `app_env="production"` with `allow_stdio_mcp=False` raising `ValueError`, `allow_stdio_mcp=True` with `allowed_stdio_commands=["npx"]` allowing `npx -y @modelcontextprotocol/server-filesystem` and rejecting `python -m http.server`, `MCPClient(transport="stdio", ...).list_tools()` calling `validate_stdio_command`, and `POST`/`PATCH /api/v1/integrations/mcp-servers` returning HTTP `400` on invalid/disallowed `stdio` commands.
- [ ] **Step 2: Run tests to verify failure**
  - Run: `cd backend; .\.venv\Scripts\pytest.exe tests/test_mcp_stdio_security.py -v`
  - Expected: FAIL (`validate_stdio_command` not defined / missing settings fields).
- [ ] **Step 3: Implement settings, `validate_stdio_command`, and API enforcement**
  - Add `allow_stdio_mcp` and `allowed_stdio_commands` to `Settings` in `backend/app/core/config.py`.
  - Add `validate_stdio_command(command: str) -> list[str]` in `backend/app/engine/mcp_client.py` and call it at the top of `MCPClient._rpc_stdio`.
  - In `backend/app/api/v1/mcp.py`, validate `endpoint_or_command` via `validate_stdio_command` when `transport == "stdio"` in both `register_mcp_server` and `update_mcp_server` (also checking effective transport/command on PATCH), raising HTTP `400 Bad Request` on `ValueError`.
- [ ] **Step 4: Run verification tests**
  - Run: `cd backend; .\.venv\Scripts\pytest.exe tests/test_mcp_stdio_security.py tests/test_mcp_server_update.py -v`
  - Expected: PASS.
- [ ] **Step 5: Commit**
  - `git add backend/app/core/config.py backend/app/engine/mcp_client.py backend/app/api/v1/mcp.py backend/tests/test_mcp_stdio_security.py`
  - `git commit -m "feat: enforce multi-tenant stdio MCP security policy"`

---

### Task 2: MCP Protocol Handshake (`stdio` + Streamable HTTP `Mcp-Session-Id`)

**Files:**
- Modify: `backend/app/engine/mcp_client.py`
- Create: `backend/tests/test_mcp_handshake.py`

**Interfaces:**
- Consumes: `validate_stdio_command` from Task 1.
- Produces:
  - `MCPClient._rpc_stdio(method: str, params: dict[str, Any] | None = None) -> Any` with full `initialize` → `notifications/initialized` → target RPC handshake and JSON-RPC `id` matching (ignoring non-JSON lines and unrelated notifications).
  - `MCPClient._rpc_sse(method: str, params: dict[str, Any] | None = None) -> Any` with `initialize` → `Mcp-Session-Id` propagation → `notifications/initialized` → target RPC, falling back to `_rpc_legacy_sse` on HTTP `400`/`404`/`405`.

- [ ] **Step 1: Write failing tests in `backend/tests/test_mcp_handshake.py`**
  - Test `_rpc_stdio` against a small temporary Python MCP fake script that requires `initialize`, emits a non-JSON debug line and a notification before replying, reads `notifications/initialized`, and returns the `tools/list` / `tools/call` response matched by `id`.
  - Test `_rpc_sse` Streamable HTTP with `httpx.MockTransport` verifying `initialize` POST, `Mcp-Session-Id` echoed on `notifications/initialized` and `tools/call`, and fallback to `_rpc_legacy_sse` when `initialize` returns HTTP `405`/`404`/`400`.
- [ ] **Step 2: Run tests to verify failure**
  - Run: `cd backend; .\.venv\Scripts\pytest.exe tests/test_mcp_handshake.py -v`
  - Expected: FAIL (`initialize` not sent / `Mcp-Session-Id` not propagated).
- [ ] **Step 3: Implement `_rpc_stdio` and `_rpc_sse` handshakes in `backend/app/engine/mcp_client.py`**
  - Keep `_rpc_legacy_sse` behavior intact. Ensure subprocess `stdin` is closed and process is terminated cleanly in `finally` on timeout or error.
- [ ] **Step 4: Run verification tests**
  - Run: `cd backend; .\.venv\Scripts\pytest.exe tests/test_mcp_handshake.py tests/test_mcp_client_extended.py tests/test_phase3_rag_mcp_copilot.py -v`
  - Expected: PASS.
- [ ] **Step 5: Commit**
  - `git add backend/app/engine/mcp_client.py backend/tests/test_mcp_handshake.py`
  - `git commit -m "feat: add stdio and Streamable HTTP MCP handshakes"`

---

### Task 3: Canonical Schema Extension for Agent OpenAPI & HTTP Tools (Pydantic + Zod 1-to-1)

**Files:**
- Modify: `backend/app/schemas/workflow.py`
- Modify: `frontend/src/schemas/workflow.ts`
- Modify: `backend/tests/test_workflow_schema.py`

**Interfaces:**
- Produces (Pydantic & Zod 1-to-1):
  - `AgentOpenApiToolBinding` / `AgentOpenApiToolBindingSchema`: `spec_url: str`, `auth_api_key_id: UUID | None = None`, `auth_header_name: str = "Authorization"`, `auth_scheme: Literal["bearer", "raw", "none"] = "bearer"`, `allowed_operations: list[str] = []`
  - `AgentHttpToolSpec` / `AgentHttpToolSpecSchema`: `name: str` (`^[a-zA-Z0-9_-]{1,64}$`), `description: str`, `method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"`, `url: str`, `headers: dict[str, str] = {}`, `auth_api_key_id: UUID | None = None`, `auth_header_name: str = "Authorization"`, `auth_scheme: Literal["bearer", "raw", "none"] = "bearer"`, `parameters_schema: dict[str, Any] = {"type": "object", "properties": {}}`
  - `AgentNodeData.openapi_tools: list[AgentOpenApiToolBinding] = []`
  - `AgentNodeData.http_tools: list[AgentHttpToolSpec] = []`

- [ ] **Step 1: Write failing tests in `backend/tests/test_workflow_schema.py`**
  - Verify existing `AgentNode` JSON without `openapi_tools`/`http_tools` still validates with `[]` defaults.
  - Verify valid `openapi_tools` and `http_tools` validate cleanly, and invalid `http_tools[].name` (spaces/symbols) or unsupported `method` fail validation.
- [ ] **Step 2: Run tests to verify failure**
  - Run: `cd backend; .\.venv\Scripts\pytest.exe tests/test_workflow_schema.py -v`
  - Expected: FAIL.
- [ ] **Step 3: Add matching Pydantic models in `backend/app/schemas/workflow.py` and Zod schemas in `frontend/src/schemas/workflow.ts`**
- [ ] **Step 4: Run verification**
  - Run: `cd backend; .\.venv\Scripts\pytest.exe tests/test_workflow_schema.py -v`
  - Run: `cd frontend; npx tsc --noEmit`
  - Expected: PASS with 0 errors.
- [ ] **Step 5: Commit**
  - `git add backend/app/schemas/workflow.py frontend/src/schemas/workflow.ts backend/tests/test_workflow_schema.py`
  - `git commit -m "feat: extend canonical AgentNode schema with openapi_tools and http_tools"`

---

### Task 4: Unified Agent Tool Runtime & LangGraph Wiring (MCP + OpenAPI + HTTP)

**Files:**
- Modify: `backend/app/engine/tool_runtime.py`
- Modify: `backend/app/engine/nodes.py`
- Modify: `backend/app/api/v1/executions.py`
- Modify: `backend/app/workers/tasks.py`
- Create: `backend/tests/test_agent_api_tools.py`

**Interfaces:**
- Consumes: `AgentOpenApiToolBinding`, `AgentHttpToolSpec` from Task 3; `validate_http_url`, `fetch_openapi_spec`, `parse_openapi_spec`, `invoke_openapi_tool` from `app.engine.mcp_client`.
- Produces:
  - `DefaultAgentToolProvider(db, tenant_id, workspace_id, *, http_client=None, api_key_resolver=None)`
  - `DefaultAgentToolProvider.list_agent_tools(mcp_server_ids, allowed_tool_names=None, openapi_tools=None, http_tools=None) -> list[DynamicToolSpec]`
  - `DefaultAgentToolProvider.call_tool(tool_name, arguments) -> dict[str, Any]` dispatching MCP, OpenAPI, and custom HTTP tools with on-demand decrypted auth headers and deterministic duplicate-name disambiguation.
  - `build_agent_tool_provider(db, tenant_id, workspace_id, *, http_client=None, api_key_resolver=None) -> DefaultAgentToolProvider`

- [ ] **Step 1: Write failing tests in `backend/tests/test_agent_api_tools.py`**
  - Test `AgentNode` autonomously calling an OpenAPI operation (`GET`/`POST`), a custom HTTP tool (`{id}` path substitution + query params for `GET`/`DELETE` + JSON body for `POST`/`PUT`/`PATCH`), and mixed MCP + OpenAPI + HTTP tools in one run.
  - Test duplicate tool name disambiguation so bindings/auth headers are never silently overwritten.
  - Test that decrypted `ApiKey` secrets never appear in error strings, `step_metrics`, or `context`.
  - Test backward compatibility with existing mock `AgentToolProvider` that only implements `list_tools`.
- [ ] **Step 2: Run tests to verify failure**
  - Run: `cd backend; .\.venv\Scripts\pytest.exe tests/test_agent_api_tools.py -v`
  - Expected: FAIL.
- [ ] **Step 3: Implement unified tool discovery/dispatch in `tool_runtime.py`, invoke `list_agent_tools` in `nodes.py` when `openapi_tools`/`http_tools` are present, and pass `api_key_resolver` to `build_agent_tool_provider` in `executions.py` and `tasks.py`.**
- [ ] **Step 4: Run verification tests**
  - Run: `cd backend; .\.venv\Scripts\pytest.exe tests/test_agent_api_tools.py tests/test_agent_tool_calling.py tests/test_tool_runtime.py tests/test_execution_tool_wiring.py -v`
  - Expected: PASS.
- [ ] **Step 5: Commit**
  - `git add backend/app/engine/tool_runtime.py backend/app/engine/nodes.py backend/app/api/v1/executions.py backend/app/workers/tasks.py backend/tests/test_agent_api_tools.py`
  - `git commit -m "feat: support autonomous OpenAPI and HTTP tool calling in AgentNode"`

---

### Task 5: Frontend `ToolNode` `static_params` Editor (`InspectorToolParamsSection.tsx`)

**Files:**
- Create: `frontend/src/components/panels/InspectorToolParamsSection.tsx`
- Modify: `frontend/src/components/panels/NodeInspector.tsx`

**Interfaces:**
- Produces:
  - `InspectorToolParamsSection({ toolKind: "http" | "openapi" | "mcp", staticParams: Record<string, unknown>, onChangeStaticParams: (next: Record<string, unknown>) => void, disabled?: boolean })`

- [ ] **Step 1: Create `frontend/src/components/panels/InspectorToolParamsSection.tsx`**
  - For `http`: Method selector (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`), Headers key/value list, Query Params key/value list, JSON Body textarea with inline parse error (never overwriting `staticParams` when JSON is invalid).
  - For `openapi` and `mcp`: JSON Arguments textarea with inline parse error and hint for `{{last_output}}`, `{{input.*}}`, `{{context.*}}`.
  - Disable all inputs when `disabled={isLinked}`.
- [ ] **Step 2: Wire `InspectorToolParamsSection` into `NodeInspector.tsx` for `tool` nodes (`http`, `openapi`, `mcp`).**
- [ ] **Step 3: Run frontend typecheck and lint**
  - Run: `cd frontend; npx tsc --noEmit; npm run lint`
  - Expected: PASS with 0 errors.
- [ ] **Step 4: Commit**
  - `git add frontend/src/components/panels/InspectorToolParamsSection.tsx frontend/src/components/panels/NodeInspector.tsx`
  - `git commit -m "feat: add ToolNode static_params editor to NodeInspector"`

---

### Task 6: Frontend `AgentNode` OpenAPI & HTTP Tools Editor (`InspectorApiToolsSection.tsx`)

**Files:**
- Create: `frontend/src/components/panels/InspectorApiToolsSection.tsx`
- Modify: `frontend/src/components/panels/NodeInspector.tsx`

**Interfaces:**
- Consumes: `AgentOpenApiToolBinding`, `AgentHttpToolSpec` types from `frontend/src/schemas/workflow.ts`, `previewOpenApiTools` from `frontend/src/lib/api.ts`, `InspectorKeySection`.
- Produces:
  - `InspectorApiToolsSection({ openapiTools, httpTools, onChangeOpenApiTools, onChangeHttpTools, disabled?: boolean, hasToken: boolean })`

- [ ] **Step 1: Create `frontend/src/components/panels/InspectorApiToolsSection.tsx`**
  - OpenAPI Bindings section: add/remove binding, `spec_url`, "Preview Operations" button (reusing `previewOpenApiTools`), operation toggle pills (empty = allow all), `InspectorKeySection`, `auth_header_name`, `auth_scheme`.
  - Custom HTTP Tools section: add/remove tool, `name`, `description`, `method`, `url`, `InspectorKeySection`, `auth_header_name`, `auth_scheme`, validated `parameters_schema` JSON textarea (inline error without overwriting valid schema).
  - Disable all inputs when `disabled={isLinked}` or `!hasToken` where appropriate.
- [ ] **Step 2: Wire `InspectorApiToolsSection` into `NodeInspector.tsx` inside the `selected.type === "agent"` block right after `InspectorMcpSection`.**
- [ ] **Step 3: Run frontend typecheck and lint**
  - Run: `cd frontend; npx tsc --noEmit; npm run lint`
  - Expected: PASS with 0 errors.
- [ ] **Step 4: Commit**
  - `git add frontend/src/components/panels/InspectorApiToolsSection.tsx frontend/src/components/panels/NodeInspector.tsx`
  - `git commit -m "feat: add AgentNode OpenAPI and HTTP tools editor to NodeInspector"`
