# Inspector Quick Key & MCP/API Connection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable users to attach and rotate encrypted LLM API keys, MCP server auth headers, and HTTP/OpenAPI API keys directly from `NodeInspector` without storing plaintext secrets in workflow JSON.

**Architecture:** Reuse the existing AES-256-GCM encrypted `api_keys` and `mcp_servers` tables by adding a `PATCH` endpoint for MCP servers, extending `ToolNodeData` with optional `auth_api_key_id`/`auth_header_name`/`auth_scheme` references injected at runtime by `build_tool_executor`, and exposing a Zustand `useIntegrationsStore` plus focused `InspectorKeySection` and `InspectorMcpSection` components inside `NodeInspector`.

**Tech Stack:** FastAPI, Pydantic v2, SQLAlchemy 2.0 async, AES-256-GCM (`app.core.crypto`), Next.js 15, TypeScript (Strict), Zod, Zustand, Tailwind CSS.

**Spec:** `docs/superpowers/specs/2026-12-20-inspector-quick-keys-mcp-design.md`

## Global Constraints
1. **Zero Plaintext Secrets (`AGENTS.md` #3):** Never store raw API keys or auth headers in `WorkflowDefinition` JSON or return them in API responses. Encrypt at rest with `encrypt_secret(..., aad=str(ctx.tenant_id))` and decrypt in memory immediately before execution.
2. **Strict Multi-Tenant Isolation (`AGENTS.md` #1):** All DB queries on `ApiKey` and `McpServer` MUST filter by both `tenant_id == ctx.tenant_id` and `workspace_id == ctx.workspace_id`.
3. **Single Source of Truth (`AGENTS.md` #5):** `backend/app/schemas/workflow.py` (`extra="forbid"`) and `frontend/src/schemas/workflow.ts` (`.strict()`) MUST mirror each other 1-to-1 with backward-compatible defaults.
4. **Windows PowerShell 5.1:** Never use `&&` in `run_command`; use `;` and check exit codes. Backend pytest binary is `backend\.venv\Scripts\pytest.exe`.

## Review Focus
- Updating an MCP server's `name` without sending `auth_headers` must preserve existing `encrypted_auth_headers`.
- Cross-tenant or missing `server_id` in `PATCH /api/v1/integrations/mcp-servers/{server_id}` must return `404`.
- `ToolNode` with `auth_scheme="none"` must never inject an auth header even if `auth_api_key_id` is set.
- `ToolNode` HTTP execution must not mutate `node.data.static_params` when merging auth headers.
- Inline key forms must clear plaintext secret values from React state immediately after submission.

---

### Task 1: Backend `PATCH /api/v1/integrations/mcp-servers/{server_id}` Endpoint

**Files:**
- Modify: `backend/app/api/v1/mcp.py`
- Create: `backend/tests/test_mcp_server_update.py`

**Interfaces:**
- Produces: `McpServerUpdateRequest` and `PATCH /api/v1/integrations/mcp-servers/{server_id}` returning `McpServerResponse` (`has_auth_headers: bool`, never plaintext headers).

- [ ] **Step 1: Write failing tests in `backend/tests/test_mcp_server_update.py`**
  - Test updating `name` without `auth_headers` preserves existing encrypted headers (`has_auth_headers=True`).
  - Test updating `auth_headers` rotates ciphertext and decrypts to new headers with `aad=str(tenant_id)`.
  - Test `clear_auth_headers=True` sets `encrypted_auth_headers=None` (`has_auth_headers=False`).
  - Test cross-tenant or missing `server_id` returns `404`.
- [ ] **Step 2: Run test to verify failure**
  - Run: `backend\.venv\Scripts\pytest.exe backend\tests\test_mcp_server_update.py -v`
- [ ] **Step 3: Implement `McpServerUpdateRequest` and `update_mcp_server` in `backend/app/api/v1/mcp.py`**
  - Fields: `name`, `transport`, `endpoint_or_command`, `auth_headers`, `clear_auth_headers: bool = False`, `is_active`.
  - Filter strictly by `id`, `tenant_id`, `workspace_id`.
- [ ] **Step 4: Run test to verify pass**
  - Run: `backend\.venv\Scripts\pytest.exe backend\tests\test_mcp_server_update.py -v`
- [ ] **Step 5: Commit**

### Task 2: Encrypted `auth_api_key_id` Support for `ToolNode` (`http` & `openapi`)

**Files:**
- Modify: `backend/app/schemas/workflow.py` (`ToolNodeData`)
- Modify: `frontend/src/schemas/workflow.ts` (`ToolNodeDataSchema`)
- Modify: `backend/app/engine/tool_runtime.py` (`build_tool_executor`)
- Modify: `backend/app/api/v1/executions.py` (`_build_runtime`)
- Modify: `backend/tests/test_tool_runtime.py`, `backend/tests/test_workflow_schema.py`

**Interfaces:**
- Produces:
  - `ToolNodeData.auth_api_key_id: UUID | None = None`
  - `ToolNodeData.auth_header_name: str = "Authorization"` (`min_length=1, max_length=100`)
  - `ToolNodeData.auth_scheme: Literal["bearer", "raw", "none"] = "bearer"`
  - `build_tool_executor(..., api_key_resolver: ApiKeyResolver | None = None)`

- [ ] **Step 1: Add failing tests in `backend/tests/test_workflow_schema.py` and `backend/tests/test_tool_runtime.py`**
  - Schema accepts new fields and remains backward-compatible when omitted.
  - HTTP tool with `auth_api_key_id` + `bearer` sends `Authorization: Bearer <secret>` without mutating `static_params`.
  - HTTP tool with `auth_api_key_id` + `raw` + `X-API-Key` sends `X-API-Key: <secret>`.
  - OpenAPI tool with `auth_api_key_id` passes auth header to both spec fetch and operation invocation.
  - `auth_scheme="none"` does not inject header even if `auth_api_key_id` is set.
- [ ] **Step 2: Run tests to verify failure**
  - Run: `backend\.venv\Scripts\pytest.exe backend\tests\test_tool_runtime.py backend\tests\test_workflow_schema.py -v`
- [ ] **Step 3: Implement schema fields and runtime header injection**
  - Update `backend/app/schemas/workflow.py`, `frontend/src/schemas/workflow.ts`, `backend/app/engine/tool_runtime.py`, and `backend/app/api/v1/executions.py`.
- [ ] **Step 4: Run tests to verify pass**
  - Run: `backend\.venv\Scripts\pytest.exe backend\tests\test_tool_runtime.py backend\tests\test_workflow_schema.py -v`
- [ ] **Step 5: Commit**

### Task 3: Frontend Integrations API Client & Zustand Store

**Files:**
- Modify: `frontend/src/lib/api.ts`
- Create: `frontend/src/stores/integrationsStore.ts`

**Interfaces:**
- Produces:
  - Types: `ApiKeyRecord`, `McpServerRecord`, `DiscoveredToolRecord`
  - API functions: `listApiKeys`, `createApiKey`, `deleteApiKey`, `listMcpServers`, `createMcpServer`, `updateMcpServer`, `deleteMcpServer`, `listMcpServerTools`, `previewOpenApiTools`
  - Store: `useIntegrationsStore`

- [ ] **Step 1: Add integration types and API functions to `frontend/src/lib/api.ts`**
- [ ] **Step 2: Create `frontend/src/stores/integrationsStore.ts`**
- [ ] **Step 3: Verify TypeScript compiles**
  - Run: `cd frontend; npm run typecheck`
- [ ] **Step 4: Commit**

### Task 4: Quick API Key & MCP/API Connection UI in `NodeInspector`

**Files:**
- Create: `frontend/src/components/panels/InspectorKeySection.tsx`
- Create: `frontend/src/components/panels/InspectorMcpSection.tsx`
- Modify: `frontend/src/components/panels/NodeInspector.tsx`

**Interfaces:**
- Consumes: `useIntegrationsStore`, `previewOpenApiTools` from Task 3.

- [ ] **Step 1: Create `InspectorKeySection.tsx`** (dropdown + inline `+ Quick Add Key`, clears secret input on submit).
- [ ] **Step 2: Create `InspectorMcpSection.tsx`** (`multi` and `single` modes, auth badges, inline `Update Key` with `Clear Auth`, inline `+ Quick Connect MCP`, `Discover Tools`).
- [ ] **Step 3: Wire both components into `NodeInspector.tsx`** for `agent`, `supervisor`, `router`, and `tool` (`mcp`, `http`, `openapi`), respecting `isLinked` and signed-out state.
- [ ] **Step 4: Verify frontend typecheck & build**
  - Run: `cd frontend; npm run typecheck; npm run build`
- [ ] **Step 5: Commit**
