# Agentic Tool Execution (MCP + OpenAPI + Agent Tool-Calling) — Design Spec

**Date:** 2026-12-20
**Status:** Approved by user (Approach B)
**Branch:** `feat/agentic-tool-execution`

## Intent & Why
Turn enterprise processes (CRM/ERP queries, ticketing, invoice lookups, post-approval actions) into genuinely agentic workflows while guaranteeing zero-adaptation compatibility with external mock services exposing OpenAPI 3.x (`/openapi.json`) and MCP SSE endpoints.

## Goals
1. Wire `tool_executor` and `agent_tool_provider` onto `ExecutionRuntime` in `executions.py` (execute, stream, resume, dev-stream, dev-resume) and Celery `tasks.py`.
2. Execute `ToolNode` across `mcp`, `openapi` (fetch `/openapi.json` from `openapi_spec_url`), `http`, and existing `rag` kinds through one shared runtime module.
3. Support both modern Streamable HTTP (`POST`) and legacy dual-endpoint MCP SSE (`GET /sse` -> `event: endpoint` -> `POST /messages`) in `MCPClient`.
4. Add bounded LLM tool-calling in `LiteLLMClient` and `build_agent_node` using `AgentNode.data.mcp_server_ids` and optional `tool_ids` filter.
5. Add `GET /api/v1/integrations/mcp-servers/{server_id}/tools` and `spec_url` support on `POST /api/v1/integrations/openapi/preview-tools`.

## Non-Goals
- No new database tables or Alembic migrations (`McpServer`, `ToolNodeData`, `AgentNodeData` already exist).
- No changes to the canonical `WorkflowDefinition` schema.
- No frontend Studio UI changes.
- No new heavy dependencies (zero added packages; keep RAM under 1 GB).

## Approaches Considered
- **Approach A (`ToolNode` only + dual-mode MCP SSE):** Solves deterministic steps quickly, but agents cannot autonomously choose and invoke tools at runtime.
- **Approach B (Selected — Full Agentic Package):** Combines deterministic `ToolNode` execution, autonomous `AgentNode` tool-calling, and dual-mode MCP SSE in one cohesive pass.
- **Approach C (Two-phase A then B):** Splits the same work into two rounds; unnecessary since we can deliver B cleanly now.

## Security & Architectural Guardrails
1. **Strict Multi-Tenant Isolation:** Every `McpServer` query MUST filter by `tenant_id`, `workspace_id`, and `is_active == True` inside the tenant-scoped DB session.
2. **Zero Plaintext Secrets:** Decrypt `McpServer.encrypted_auth_headers` via `decrypt_secret(val, aad=str(tenant_id))` only in memory immediately before execution. Never log decrypted headers or include them in `step_metrics`, `context`, or error messages.
3. **Low-RAM Constraint:** Zero new dependencies; use existing `httpx`, `litellm`, `sqlalchemy`, `pydantic`, `fastapi`.
4. **Execution Safety:** `AgentNode` tool-calling loop enforces `max_tool_iterations` (default `8`), calls `_check_cost_guardrail` before every LLM call, and accumulates token usage + USD cost across all turns. Only `http://` and `https://` URLs are allowed for OpenAPI/HTTP calls (`localhost` allowed in `development`/`test` for mock services).
5. **Backward Compatibility:** `WorkflowDefinition` schema is unchanged. Existing mock LLM clients in tests that do not accept `tools` kwargs keep working because `build_agent_node` MUST NOT pass `tools` kwarg to `acomplete` when no tools are bound.

## Components
1. `backend/app/engine/mcp_client.py`: `validate_http_url`, `fetch_openapi_spec`, `dynamic_tool_to_openai_schema`, and dual-mode `MCPClient._rpc_sse` (Streamable HTTP POST with automatic fallback to legacy `GET /sse` -> `POST /messages` on HTTP 405/404/400).
2. `backend/app/engine/llm.py`: `LLMToolCall`, `LLMCallResult.tool_calls`, optional `tools` / `tool_choice` params on `LLMClient.acomplete` and `LiteLLMClient.acomplete`.
3. `backend/app/engine/tool_runtime.py` (new): `resolve_template_params`, `build_tool_executor`, `DefaultAgentToolProvider`, `build_agent_tool_provider`.
4. `backend/app/engine/nodes.py`: `AgentToolProvider` protocol, `ExecutionRuntime.agent_tool_provider` & `max_tool_iterations = 8`, bounded tool-calling loop in `build_agent_node` with error recovery and `step_metrics` tracking.
5. `backend/app/api/v1/executions.py`, `backend/app/workers/tasks.py`, `backend/app/api/v1/mcp.py`: wire runtime in all execution paths and expose MCP tool discovery + OpenAPI URL preview.
