# Agentic Tool Execution (MCP + OpenAPI + Agent Tool-Calling) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Wire deterministic `ToolNode` execution (`mcp`, `openapi`, `http`, `rag`), dual-mode MCP SSE (Streamable HTTP + legacy SSE), and bounded autonomous `AgentNode` tool-calling across FastAPI executions and Celery workers.

**Architecture:** Extend `mcp_client.py` with URL validation, OpenAPI URL fetching, OpenAI schema conversion, and legacy SSE fallback. Add `tool_calls` support to `llm.py`. Centralize tenant-scoped tool resolution/caching in a new `tool_runtime.py`, integrate a bounded tool-calling loop into `nodes.py`, and wire everything into `executions.py`, `tasks.py`, and `mcp.py`.

**Tech Stack:** Python 3.12+, FastAPI, SQLAlchemy 2.0 async, httpx, LiteLLM SDK, Pydantic v2, pytest.

**Spec:** `docs/superpowers/specs/2026-12-20-agentic-tool-execution-design.md`

## Global Constraints
1. **Strict Multi-Tenant Isolation:** Every `McpServer` query MUST filter by `tenant_id`, `workspace_id`, and `is_active == True` inside the tenant-scoped DB session.
2. **Zero Plaintext Secrets:** Decrypt `McpServer.encrypted_auth_headers` via `decrypt_secret(val, aad=str(tenant_id))` only in memory immediately before execution. NEVER log decrypted headers or include them in `step_metrics`, `context`, or error messages.
3. **Low-RAM Constraint:** Zero new dependencies; use only existing `httpx`, `litellm`, `sqlalchemy`, `pydantic`, `fastapi`.
4. **Execution Safety:** `AgentNode` tool-calling loop MUST enforce `max_tool_iterations` (default `8`), call `_check_cost_guardrail` before every LLM call, and accumulate token usage + USD cost across all turns. Only `http://` and `https://` URLs are allowed for OpenAPI/HTTP calls.
5. **Backward Compatibility:** `WorkflowDefinition` schema does NOT change. Existing `FakeLLMClient` / `SequencedFakeLLM` in tests do NOT accept `tools` kwarg — `build_agent_node` MUST NOT pass `tools` kwarg to `acomplete` when no tools are bound.

## Review Focus
1. Legacy MCP SSE servers returning `405`/`404`/`400` on `POST /sse` and delivering JSON-RPC results asynchronously over the `GET /sse` stream after `POST /messages` returns HTTP `202`.
2. Malformed JSON in LLM `tool_call.function.arguments` must safely fall back to `{"_raw": raw_str}` instead of crashing execution.
3. Cross-tenant or inactive `McpServer` IDs referenced by `ToolNode` or `AgentNode` must be denied without leaking decrypted auth headers or server existence.
4. `AgentNode` hitting `max_tool_iterations` with pending tool calls must stop looping, check `_check_cost_guardrail`, make one final no-tools summarization call, and set `tool_loop_limit_reached = True`.
5. `ToolNode` with `openapi_spec_url` returning relative `servers[0].url` (or omitting `servers`) must resolve `base_url` against `spec_url` origin cleanly.

---

### Task 1: Dual-Mode MCP SSE, OpenAPI URL Fetcher & OpenAI Schema Converter

**Files:**
- Modify: `backend/app/engine/mcp_client.py`
- Create: `backend/tests/test_mcp_client_extended.py`

**Interfaces:**
- Produces:
  - `validate_http_url(url: str) -> str`
  - `async def fetch_openapi_spec(spec_url: str, *, auth_headers: dict[str, str] | None = None, http_client: httpx.AsyncClient | None = None, timeout: float = 15.0) -> tuple[dict[str, Any], str]`
  - `def dynamic_tool_to_openai_schema(tool: DynamicToolSpec) -> dict[str, Any]`
  - Dual-mode `MCPClient._rpc_sse` with `_rpc_legacy_sse` fallback on HTTP `405`, `404`, or `400`.

- [ ] **Step 1: Write failing tests in `backend/tests/test_mcp_client_extended.py`** covering `validate_http_url`, `fetch_openapi_spec` (absolute/relative/missing `servers`), `dynamic_tool_to_openai_schema`, and `MCPClient` legacy SSE fallback (`POST` 405 -> `GET /sse` -> `event: endpoint` -> `initialize` -> `notifications/initialized` -> target RPC `POST` returning 202 and response over SSE stream, plus direct 200 JSON response and JSON-RPC error).
- [ ] **Step 2: Run pytest and confirm failure.**
- [ ] **Step 3: Implement the new helpers and legacy SSE fallback in `backend/app/engine/mcp_client.py`.**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_mcp_client_extended.py tests/test_phase3_rag_mcp_copilot.py -v` and confirm all pass.**
- [ ] **Step 5: Commit.**

---

### Task 2: LiteLLM Tool-Calling Support

**Files:**
- Modify: `backend/app/engine/llm.py`
- Create: `backend/tests/test_llm_tool_calling.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True, slots=True) class LLMToolCall`: `id: str`, `name: str`, `arguments: dict[str, Any]`
  - `LLMCallResult.tool_calls: tuple[LLMToolCall, ...] = ()`
  - `LLMClient.acomplete` & `LiteLLMClient.acomplete` accepting `messages: list[dict[str, Any]]`, `tools: list[dict[str, Any]] | None = None`, `tool_choice: str | dict[str, Any] | None = None`.

- [ ] **Step 1: Write failing tests in `backend/tests/test_llm_tool_calling.py`** covering object/dict `tool_calls` parsing, invalid JSON fallback `{"_raw": raw_str}`, omitting `tools`/`tool_choice` when `None`, and default empty `tool_calls`.
- [ ] **Step 2: Run pytest and confirm failure.**
- [ ] **Step 3: Implement in `backend/app/engine/llm.py`.**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_llm_tool_calling.py tests/test_engine_compiler.py -v` and confirm all pass.**
- [ ] **Step 5: Commit.**

---

### Task 3: Central Multi-Tenant Tool Runtime

**Files:**
- Create: `backend/app/engine/tool_runtime.py`
- Create: `backend/tests/test_tool_runtime.py`

**Interfaces:**
- Consumes: `validate_http_url`, `fetch_openapi_spec`, `parse_openapi_spec`, `invoke_openapi_tool`, `MCPClient`, `DynamicToolSpec` from `app.engine.mcp_client`; `decrypt_secret` from `app.core.crypto`; `McpServer` from `app.db.models`.
- Produces:
  - `resolve_template_params(params: dict[str, Any], state: WorkflowState) -> dict[str, Any]`
  - `build_tool_executor(db: AsyncSession | None, tenant_id: UUID, workspace_id: UUID, *, rag_retriever: RagRetriever | None = None, http_client: httpx.AsyncClient | None = None) -> ToolExecutor`
  - `class DefaultAgentToolProvider` (`list_tools`, `call_tool`)
  - `build_agent_tool_provider(db: AsyncSession, tenant_id: UUID, workspace_id: UUID, *, http_client: httpx.AsyncClient | None = None) -> DefaultAgentToolProvider`

- [ ] **Step 1: Write failing tests in `backend/tests/test_tool_runtime.py`** covering `resolve_template_params`, MCP execution with decrypted auth headers, cross-tenant/inactive denial, OpenAPI fetch & run-scoped caching, HTTP execution + invalid URL rejection, RAG delegation, and `DefaultAgentToolProvider` filtering/routing.
- [ ] **Step 2: Run pytest and confirm failure.**
- [ ] **Step 3: Implement `backend/app/engine/tool_runtime.py`.**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_tool_runtime.py -v` and confirm all pass.**
- [ ] **Step 5: Commit.**

---

### Task 4: AgentNode Tool-Calling Loop & ExecutionRuntime Integration

**Files:**
- Modify: `backend/app/engine/nodes.py`
- Create: `backend/tests/test_agent_tool_calling.py`

**Interfaces:**
- Consumes: `dynamic_tool_to_openai_schema`, `DynamicToolSpec` from `app.engine.mcp_client`.
- Produces:
  - `AgentToolProvider` Protocol (`list_tools`, `call_tool`)
  - `ExecutionRuntime.agent_tool_provider: AgentToolProvider | None = None`
  - `ExecutionRuntime.max_tool_iterations: int = 8`
  - Bounded tool-calling loop in `build_agent_node` with cost guardrails, token/cost accumulation, error recovery, summarization on limit, and `step_metrics` (`tool_calls_count`, `tool_names`, optional `tool_loop_limit_reached`).

- [ ] **Step 1: Write failing tests in `backend/tests/test_agent_tool_calling.py`** covering multi-turn tool call + final answer, tool error recovery, `max_tool_iterations` exhaustion with no-tools summary + `tool_loop_limit_reached=True`, cost guardrail halt mid-loop, and zero-tools backward compatibility (no `tools` kwarg passed).
- [ ] **Step 2: Run pytest and confirm failure.**
- [ ] **Step 3: Implement in `backend/app/engine/nodes.py`.**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_agent_tool_calling.py tests/test_engine_compiler.py tests/test_engine_rag.py -v` and confirm all pass.**
- [ ] **Step 5: Commit.**

---

### Task 5: Wire Runtime in `executions.py` & `tasks.py` + Discovery Endpoints in `mcp.py`

**Files:**
- Modify: `backend/app/api/v1/executions.py`
- Modify: `backend/app/workers/tasks.py`
- Modify: `backend/app/api/v1/mcp.py`
- Create: `backend/tests/test_execution_tool_wiring.py`

**Interfaces:**
- Consumes: `build_tool_executor`, `build_agent_tool_provider` from `app.engine.tool_runtime`; `fetch_openapi_spec`, `parse_openapi_spec`, `MCPClient` from `app.engine.mcp_client`.
- Produces:
  - `_build_runtime(db: AsyncSession, ctx: TenantContext) -> ExecutionRuntime` in `executions.py`
  - DB-less `tool_executor` in `stream_workflow_dev` & `resume_workflow_dev`
  - Wired `rag_retriever`, `tool_executor`, `agent_tool_provider` in `tasks.py` `_execute_workflow_bg`
  - `GET /api/v1/integrations/mcp-servers/{server_id}/tools`
  - `POST /api/v1/integrations/openapi/preview-tools` supporting `spec` or `spec_url` (422 if neither)

- [ ] **Step 1: Write failing tests in `backend/tests/test_execution_tool_wiring.py`** covering `_build_runtime`, `stream_workflow_dev` runtime wiring, `GET /api/v1/integrations/mcp-servers/{server_id}/tools` (tenant scoped + decrypted headers), and `POST /api/v1/integrations/openapi/preview-tools` with `spec_url` and 422 when empty.
- [ ] **Step 2: Run pytest and confirm failure.**
- [ ] **Step 3: Implement wiring in `executions.py`, `tasks.py`, and `mcp.py`.**
- [ ] **Step 4: Run `cd backend; .\.venv\Scripts\pytest.exe tests/test_execution_tool_wiring.py -v` and then full suite `cd backend; .\.venv\Scripts\pytest.exe -q`.**
- [ ] **Step 5: Commit.**
