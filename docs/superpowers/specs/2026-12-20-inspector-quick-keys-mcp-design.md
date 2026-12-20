# Spec 1 Design: Inspector Quick Key & MCP/API Connection

**Date:** 2026-12-20
**Status:** Approved

## Intent & Why
Users designing multi-agent workflows currently have to leave the Studio canvas and `NodeInspector` to manage LLM BYOK API keys or MCP/API credentials, and `ToolNode` (`http` / `openapi`) has no encrypted API key reference field. This spec enables configuring LLM keys, MCP servers, and external API credentials directly from the right-hand `NodeInspector` panel without exposing plaintext secrets in workflow JSON.

## Goals
- Add `PATCH /api/v1/integrations/mcp-servers/{server_id}` so existing MCP server settings and encrypted auth headers can be updated/rotated or cleared from the Inspector.
- Add encrypted `auth_api_key_id`, `auth_header_name`, and `auth_scheme` fields to `ToolNodeData` (backend Pydantic + frontend Zod) and inject resolved headers in memory for `http` and `openapi` tools at execution time.
- Add frontend integrations API client functions and a Zustand store (`useIntegrationsStore`).
- Add inline quick-add key and quick-connect MCP/API UI inside `NodeInspector` for `Agent`, `Supervisor`, `Router`, and `Tool` nodes, respecting pool-node lock (`isLinked`) and signed-out state.

## Non-Goals (Deferred to Spec 2)
- Multimodal file/PDF/image inputs and outputs or image generation/editing tools.
- Resizable / expandable Run Input & Output panel UI.

## Constraints
- **Zero Plaintext Secrets (`AGENTS.md` #3):** Never write raw API keys or auth headers into `WorkflowDefinition` JSON or return them in API responses. Encrypt with `AES-256-GCM` (`encrypt_secret(..., aad=str(ctx.tenant_id))`) and decrypt in memory immediately before execution.
- **Strict Multi-Tenant Isolation (`AGENTS.md` #1):** All DB queries on `ApiKey` and `McpServer` filter by both `tenant_id == ctx.tenant_id` and `workspace_id == ctx.workspace_id`.
- **Single Source of Truth (`AGENTS.md` #5):** `backend/app/schemas/workflow.py` (`extra="forbid"`) and `frontend/src/schemas/workflow.ts` (`.strict()`) mirror each other 1-to-1 with backward-compatible defaults.
- **Low-RAM Constraint:** Reuse existing `api_keys` and `mcp_servers` tables and APIs; no extra services or heavy dependencies.

## Approaches Considered
1. **Approach 1 (Selected): Encrypted `api_keys` / `mcp_servers` reuse + inline Inspector quick-connect forms.** No extra services, keeps RAM low, enforces zero plaintext secrets in workflow JSON, and lets users add/rotate keys right inside `NodeInspector`.
2. **Approach 2: Inline Base64 / separate settings page only.** Rejected because leaving the Inspector breaks the quick-key workflow the user requested.
3. **Approach 3: New object storage + new canvas node types.** Deferred/rejected as unnecessary complexity for credential management.

## Design Summary
- **Backend `PATCH /api/v1/integrations/mcp-servers/{server_id}`:** Updates `name`, `transport`, `endpoint_or_command`, `is_active`, and optionally replaces/rotates or clears `encrypted_auth_headers` using tenant-scoped AAD. Response includes `has_auth_headers: bool` only.
- **Backend & Frontend `ToolNodeData` auth fields:**
  - `auth_api_key_id: UUID | None = None`
  - `auth_header_name: str = "Authorization"` (1–100 chars)
  - `auth_scheme: Literal["bearer", "raw", "none"] = "bearer"`
  - `build_tool_executor` accepts optional `api_key_resolver` and injects auth headers into `http` and `openapi` requests without mutating `node.data.static_params`.
- **Frontend UI:**
  - `InspectorKeySection.tsx`: Dropdown + inline "+ Quick Add Key" (encrypts on backend, auto-selects returned UUID, clears plaintext from React state immediately).
  - `InspectorMcpSection.tsx`: `multi` mode (AgentNode) and `single` mode (ToolNode `mcp`) with `Key ✓` / `No auth` badges, inline "Update Key" (with Clear Auth), inline "+ Quick Connect MCP", and "Discover Tools".
  - `NodeInspector.tsx`: Wires key selection into `agent`, `supervisor`, `router`, and `tool` (`http`/`openapi`), and MCP management into `agent` and `tool` (`mcp`).
