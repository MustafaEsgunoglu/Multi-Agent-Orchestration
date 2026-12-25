# Tying Up Loose Ends — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` to implement this plan task-by-task (fresh implementer subagent + task reviewer per task, then final whole-branch review and `superpowers:verification-before-completion`). First save this complete plan to `docs/superpowers/plans/2026-12-25-tying-up-loose-ends.md` and commit it, then execute Tasks 1–8 sequentially without pausing between tasks.

**Goal:** Resolve all overlooked bugs, security/RLS/guardrail gaps, runtime parity issues, schema drifts, and UI state-sync defects across the backend and frontend without adding new features.

**Architecture:** Strictly adheres to `AGENTS.MD`: FastAPI + SQLAlchemy 2.0 async + PostgreSQL 16/pgvector with RLS, LangGraph + `AsyncPostgresSaver`, Celery + Redis, PyMuPDF, in-process LiteLLM, AES-256-GCM BYOK encryption, and Next.js 15 + React Flow + Zustand + Zod.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, LangGraph, Celery, Pytest; TypeScript, Next.js 15, React Flow, Zustand, Zod.

## Global Constraints (from `AGENTS.MD`)
- Strict multi-tenant isolation: every customer data table includes `tenant_id` (UUID, indexed) and `workspace_id`, with PostgreSQL RLS (`app.current_tenant_id`).
- Low-RAM (<1 GB): no Docling, Unstructured, local ML/OCR/embedding models, or extra DBs.
- Zero plaintext secrets: BYOK keys and MCP/OAuth secrets encrypted with AES-256-GCM; never logged or returned raw in HTTP errors, SSE events, or tool outputs.
- Execution safety: `recursion_limit` (default 25, max 50), `timeout_seconds`, token usage + USD cost tracking per step.
- Single Source of Truth: frontend Zod `WorkflowDefinitionSchema` must match backend Pydantic `WorkflowDefinition` including graph integrity rules.
- No new features — only bug fixes, hardening, parity, and cleanup.

## Review Focus
1. Unauthenticated / cross-tenant leaks: `POST /api/v1/executions/attachments/parse`, `users` RLS, `RunStep.workspace_id`, and frontend sign-out store/localStorage cleanup.
2. HITL + SSE persistence end-to-end: streamed runs must persist `RunStep`s and `waiting_for_approval` / `completed` / `failed` states so `POST /runs/{run_id}/resume` succeeds without `409 Conflict` or duplicate `RunStep`s.
3. Secret redaction: raw exceptions and `200 OK` HTTP/OpenAPI/image tool responses must never leak decrypted BYOK keys or OAuth/MCP tokens.
4. Worker & event-loop safety: Celery tasks must dispose per-task `NullPool` engines and match `api/v1` ingestion (`embedding_model`, `search_vector`) and execution (`pool_resolver`, `workspace_id`, failure persistence).
5. Canvas state integrity: saving/running dirty workflows, multi-gate HITL modals, preserving `timeout_seconds`/`max_cost_usd`/`variables`, and cleaning up `managed_agent_ids` on node deletion.

---

### Task 1: Backend Security, Config Guardrails, Auth & DB Lifecycle Hardening

**Files:**
- Modify: `backend/app/core/config.py`
- Modify: `backend/app/core/oauth.py`
- Modify: `backend/app/api/v1/oauth.py`
- Modify: `backend/app/api/v1/auth.py`
- Modify: `backend/app/api/v1/copilot.py`
- Modify: `backend/app/db/base.py`
- Modify: `backend/app/main.py`
- Modify: `backend/app/db/alembic/env.py`
- Modify: `backend/app/db/models.py`
- Create: `backend/app/db/alembic/versions/0005_users_rls_and_backfill.py`
- Modify: `backend/pyproject.toml`
- Modify: `.env.example`
- Test: `backend/tests/test_loose_ends_core.py`

**Exact Changes:**
1. `backend/app/core/config.py`: Add `@model_validator(mode="after")` on `Settings` that raises `ValueError` when `self.app_env in ("staging", "production")` and either `self.jwt_secret_key` equals the default dev string (or `< 32` chars) or `self.master_encryption_key` equals `"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="`.
2. `backend/app/core/oauth.py`: Replace hardcoded `"HS256"` (lines 218, 229) with `get_settings().jwt_algorithm`. In `resolve_valid_oauth_access_token` (around line 483), add `else: connection.expires_at = None` when `expires_in` is omitted/non-positive.
3. `backend/app/api/v1/oauth.py`: In `manual_refresh_oauth_connection` (around line 628), add `else: conn.expires_at = None` when `expires_in` is omitted/non-positive.
4. `backend/app/api/v1/auth.py`:
   - Before email lookup in `register` and `login`, set transaction-local RLS lookup context: `await db.execute(text("SELECT set_config('app.auth_email_lookup', :email, true)"), {"email": email_lower})`.
   - Wrap user `db.flush()` in `register` to catch `sqlalchemy.exc.IntegrityError` and raise `HTTPException(status_code=409, detail="An account with this email already exists.")`.
   - In `get_me`, require `User.is_active.is_(True)` (or if `not user.is_active`, raise `HTTPException(status_code=401, detail="Account is inactive.")`).
5. `backend/app/api/v1/copilot.py`: In `generate_workflow_dev` (lines 243–247), stop returning raw `str(exc)` in `HTTPException(502)` — return a generic sanitized message (`f"Copilot generation failed ({type(exc).__name__})."`).
6. `backend/app/db/base.py`: Set `pool_pre_ping=True` in `create_async_engine`.
7. `backend/app/main.py`: In `lifespan`, wrap `yield` in `try: yield finally: await get_engine().dispose()`.
8. `backend/app/db/alembic/env.py`: Escape `%` in `_db_url` via `_db_url.replace("%", "%%")` before `config.set_main_option("sqlalchemy.url", ...)`.
9. `backend/app/db/models.py`: Add `"users"` to `RLS_PROTECTED_TABLES` (or document/include it cleanly so `test_rls_sql_generation_covers_all_tenant_tables` passes), and declare the GIN indexes `Index("ix_catalog_entries_search_vector", "search_vector", postgresql_using="gin")` on `CatalogEntry.__table_args__` and `Index("ix_document_chunks_search_vector", "search_vector", postgresql_using="gin")` on `DocumentChunk.__table_args__`.
10. `backend/app/db/alembic/versions/0005_users_rls_and_backfill.py` (revision `0005_users_rls_and_backfill`, down_revision `0004_oauth_connections`):
    - Enable & force RLS on `users` with policy `tenant_isolation_users`: `USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid OR (NULLIF(current_setting('app.auth_email_lookup', true), '') IS NOT NULL AND lower(email) = lower(current_setting('app.auth_email_lookup', true))))` and `WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)`.
    - Run a `DO $$ ... END $$;` PL/pgSQL block iterating `SELECT id FROM tenants`, calling `PERFORM set_config('app.current_tenant_id', t.id::text, true)`, and updating `document_chunks SET search_vector = to_tsvector('simple', coalesce(content, '')) WHERE search_vector IS NULL`.
11. `backend/pyproject.toml`: Move `langgraph`, `langgraph-checkpoint-postgres`, `psycopg[binary]>=3.2.0`, `psycopg-pool>=3.2.0`, `litellm`, and `pymupdf` into `[project.dependencies]`. Keep `langfuse` in `[project.optional-dependencies].engine`.
12. `.env.example`: Add missing env vars from `config.py` (`DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `ALLOW_STDIO_MCP`, `ALLOWED_STDIO_COMMANDS`, `DEFAULT_RECURSION_LIMIT`, `MAX_RECURSION_LIMIT`, and `OAUTH_*` variables).

**Verification:**
- Run `pytest backend/tests/test_loose_ends_core.py backend/tests/test_api_and_rls.py backend/tests/test_oauth_core.py backend/tests/test_oauth_api.py -v` — all pass.
- Commit with `git commit -m "fix: harden config guardrails, auth, users RLS, and db lifecycle"`.

---

### Task 2: Backend Execution Persistence, HITL Checkpointer, API Auth & Endpoint Fixes

**Files:**
- Create: `backend/app/engine/checkpointer.py`
- Modify: `backend/app/main.py`
- Modify: `backend/app/api/v1/executions.py`
- Modify: `backend/app/api/v1/mcp.py`
- Modify: `backend/app/api/v1/rag.py`
- Modify: `backend/app/api/v1/workflows.py`
- Modify: `backend/app/api/v1/node_pool.py`
- Test: `backend/tests/test_loose_ends_api.py`

**Exact Changes:**
1. `backend/app/engine/checkpointer.py`:
   - Provide `async def init_checkpointer(database_url: str, app_env: str) -> BaseCheckpointSaver`, `def get_checkpointer() -> BaseCheckpointSaver`, `async def close_checkpointer() -> None`, and `def set_checkpointer_for_tests(cp: BaseCheckpointSaver | None) -> None`.
   - When `app_env != "test"`, attempt to initialize `AsyncConnectionPool` (converting `postgresql+asyncpg://` to `postgresql://`, `open=False`, `autocommit=True`, `prepare_threshold=0`) + `AsyncPostgresSaver(pool)` and call `await saver.setup()`. On `ImportError` (missing `psycopg` binary/libpq) or connection error, log a warning and fall back cleanly to `MemorySaver()`.
   - Wire `await init_checkpointer(settings.database_url, settings.app_env)` and `await close_checkpointer()` in `backend/app/main.py` `lifespan`.
2. `backend/app/api/v1/executions.py`:
   - Add `_ctx: TenantContext = Depends(get_current_tenant_context)` to `parse_execution_attachment`.
   - Replace `_DEFAULT_CHECKPOINTER` usage in `execute_workflow`, `stream_workflow_execution`, and `resume_human_approval_run` with `get_checkpointer()`.
   - Create helper `_sanitize_error_message(exc: Exception, secrets: Iterable[str] = ()) -> str` that redacts any known secret values and truncates/sanitizes provider errors.
   - In `execute_workflow`: on failure, set `run.status = "failed"`, `run.error_message = _sanitize_error_message(exc)`, `run.completed_at = datetime.now(UTC)`, call `await db.commit()` BEFORE raising `HTTPException(500, detail=f"Workflow execution failed ({type(exc).__name__}).")`.
   - In `stream_workflow_execution`: inside `event_generator()`, collect `node_completed` step events, `human_approval_required`, `run_completed`, and `run_failed` (plus unexpected exceptions). Persist new `RunStep` rows and update `ExecutionRun` (`status`, `output_payload`, `total_tokens`, `estimated_cost_usd`, `error_message`, `completed_at`) using a dedicated `async with get_session_factory()() as persist_db, persist_db.begin(): await set_tenant_context(persist_db, ctx.tenant_id)` session (commit initial `"running"` row before returning `StreamingResponse` so the separate persistence session can find it!).
   - In `resume_human_approval_run`: query existing `RunStep` count for `run.id`, only insert `result.step_metrics[existing_count:]`, wrap `compiled.aresume(...)` in `try/except` to commit `status="failed"` + sanitized `error_message` before raising `HTTPException(500)`.
   - In `get_execution_run` (line 480): add `RunStep.workspace_id == ctx.workspace_id` to the `RunStep` query.
3. `backend/app/api/v1/mcp.py`:
   - Validate SSE server URL with `validate_http_url(effective_command)` in both `register_mcp_server` and `update_mcp_server` (raise `400 Bad Request` on `ValueError`).
   - In `list_mcp_server_tools`, call `await db.commit()` after `_resolve_mcp_auth_headers` succeeds when `server.oauth_connection_id is not None` so rotated refresh tokens are never rolled back if `list_tools()` fails.
4. `backend/app/api/v1/rag.py`:
   - Wrap `parse_document_bytes(...)` in `try/except Exception as exc` raising `HTTPException(400, detail=f"Failed to parse document: {type(exc).__name__}")`.
   - Log `type(exc).__name__` instead of raw `exc` on embedding failure (lines 377–382).
   - Guard `doc.collection_id` update in `PATCH /documents/{document_id}` with `if "collection_id" in payload.model_fields_set:`.
   - Replace deprecated `status.HTTP_413_REQUEST_ENTITY_TOO_LARGE` with `status.HTTP_413_CONTENT_TOO_LARGE` and `status.HTTP_422_UNPROCESSABLE_ENTITY` (across `rag.py`, `node_pool.py`, `executions.py`, and any tests referencing them) with `status.HTTP_422_UNPROCESSABLE_CONTENT`.
5. `backend/app/api/v1/workflows.py` & `backend/app/api/v1/node_pool.py`:
   - Check `"description" in payload.model_fields_set` in PATCH endpoints so `{"description": null}` clears the field.

**Verification:**
- Run `pytest backend/tests/test_loose_ends_api.py backend/tests/test_execution_tool_wiring.py backend/tests/test_rag_collections.py backend/tests/test_node_pool_api.py -v` — all pass, zero Starlette deprecation warnings.
- Commit with `git commit -m "fix: persist streamed runs, wire AsyncPostgresSaver, and harden API endpoints"`.

---

### Task 3: Backend Engine Execution Correctness, Compiler, Timeout, Cost & Langfuse

**Files:**
- Modify: `backend/app/engine/nodes.py`
- Modify: `backend/app/engine/compiler.py`
- Modify: `backend/app/engine/llm.py`
- Test: `backend/tests/test_loose_ends_engine.py`

**Exact Changes:**
1. `backend/app/engine/nodes.py`:
   - In `build_tool_node`: append `{"role": "assistant", "content": f"[Tool {node.id} output]\n{output_text}"}` (when `output_text` is non-empty) to returned `messages` so downstream `AgentNode`s receive `ToolNode` output in conversation history.
   - In `build_human_approval_node`: when `action == "edit"` and `edited_output` is provided, append `{"role": "user", "content": f"[Human edited output at {node.id}]\n{edited_output}"}` to returned `messages`.
   - Fix Router (line ~468) and Supervisor (line ~553) route matching: check exact match (`raw_choice in options`) first; only if no exact match, fall back to substring match over `sorted(options, key=len, reverse=True)`.
   - In `build_tool_node`: for paid tools (`tool_kind == "image"`), call `_check_cost_guardrail(state, runtime)` before execution and record `image_result.estimated_cost_usd` in `step_metrics` and `total_cost_usd`.
   - In `build_agent_node`: when `node.data.structured_output_schema` is set, forward `response_format={"type": "json_schema", "json_schema": {"name": f"{node.id}_output", "schema": node.data.structured_output_schema}}` to `llm_client.acomplete`.
2. `backend/app/engine/compiler.py`:
   - Wrap `ainvoke`, `aresume`, and `astream_events` in `async with asyncio.timeout(self.definition.execution_config.timeout_seconds):`.
   - Fix branching compilation (lines 276–295):
     - For `HumanApprovalNode` and `SupervisorNode`: map missing `"reject"` or `"FINISH"` outcomes to `END` in `path_map` (and make `END` the fallback instead of routing to an unrelated branch like `"approve"`).
     - For non-branching nodes (`start`, `agent`, `tool`) with 2+ outgoing edges: add unconditional `builder.add_edge(source_id, edge.target)` for each edge instead of conditional `next_route` routing.
   - In `astream_events` error handler (line ~198): emit sanitized error (`f"{type(exc).__name__}"` or secret-redacted message) instead of raw `str(exc)`.
   - In `_run_config()`: if `settings.langfuse_public_key` and `settings.langfuse_secret_key` are non-empty, try importing Langfuse's `CallbackHandler` and attaching it to `config["callbacks"]` (gracefully skipping if unavailable).
3. `backend/app/engine/llm.py`:
   - In `acomplete`: add `elif not resolved_key and provider == "openai": resolved_key = get_settings().openai_api_key`.
   - In `acomplete`: accept optional `response_format: dict[str, Any] | None = None` and pass it to `litellm.acompletion` when provided.
   - Add `estimated_cost_usd: float = 0.0` to `ImageCallResult`, compute via `litellm.completion_cost` (best-effort fallback `0.0`), and pass `response_format="b64_json"` in `aimage_generate` when model supports it (falling back gracefully if provider rejects the parameter).

**Verification:**
- Run `pytest backend/tests/test_loose_ends_engine.py backend/tests/test_engine_compiler.py backend/tests/test_agent_tool_calling.py backend/tests/test_image_tool.py backend/tests/test_multimodal_workflow.py -v` — all pass.
- Commit with `git commit -m "fix: wire Tool/HITL messages, compiler routing, timeouts, cost tracking, and Langfuse"`.

---

### Task 4: Backend Tool Runtime, MCP Client, Copilot & Pool Resolver Hardening

**Files:**
- Modify: `backend/app/engine/tool_runtime.py`
- Modify: `backend/app/engine/mcp_client.py`
- Modify: `backend/app/engine/copilot.py`
- Modify: `backend/app/engine/pool_resolver.py`
- Test: `backend/tests/test_loose_ends_integrations.py`

**Exact Changes:**
1. `backend/app/engine/tool_runtime.py`:
   - Redact `raw_secret` unconditionally on BOTH `200 OK` and error responses across HTTP/OpenAPI tool executions (not only `if not ok`).
   - Redact resolved `api_key` from any exception message raised by `aimage_generate` / `aimage_edit` before propagating.
   - URL-encode path parameters with `urllib.parse.quote(str(val), safe="")` in `DefaultAgentToolProvider.call_tool` (around line 866).
2. `backend/app/engine/mcp_client.py`:
   - Call `validate_http_url(self.endpoint_or_command)` in `_rpc_sse` and `_rpc_legacy_sse`.
   - In `invoke_openapi_tool`: URL-encode path parameters with `urllib.parse.quote(str(arguments[p_name]), safe="")`, call `validate_http_url(url)` before executing the request, and parse JSON only when `"application/json" in content_type.lower() and response.content`.
   - In `parse_openapi_spec`: handle Swagger 2.x `in == "body"` parameters by setting `has_json_body = True`.
   - In `_parse_json_or_sse_response`: accept optional `expected_id: Any = None` and prefer the `data:` JSON-RPC object whose `id == expected_id` (falling back to the last valid JSON-RPC payload if `expected_id` is None).
   - In `_rpc_stdio`: set `stderr=asyncio.subprocess.DEVNULL` to avoid 64KB stderr pipe deadlock.
3. `backend/app/engine/copilot.py`:
   - Extend `_sanitize_integration_ids` to accept optional `valid_api_key_ids: set[str] | None = None` and `valid_collection_ids: set[str] | None = None`, and clear any `api_key_id`, `auth_api_key_id`, or `rag_collection_ids` entries not present in the workspace's owned sets. Update `backend/app/api/v1/copilot.py` to pass the workspace's valid IDs.
4. `backend/app/engine/pool_resolver.py`:
   - In `sync_workflow_node_usages`, query `(NodePool.id, NodePool.node_type)` and only insert `WorkflowNodeUsage` when `pool_type == node.type`.

**Verification:**
- Run `pytest backend/tests/test_loose_ends_integrations.py backend/tests/test_tool_runtime.py backend/tests/test_mcp_client_extended.py backend/tests/test_mcp_handshake.py backend/tests/test_copilot_integration_awareness.py backend/tests/test_node_pool_resolver.py -v` — all pass.
- Commit with `git commit -m "fix: harden tool secret redaction, SSRF/URL encoding, Copilot ID sanitization, and pool usages"`.

---

### Task 5: Backend RAG Retriever & Celery Worker Parity

**Files:**
- Modify: `backend/app/rag/retriever.py`
- Modify: `backend/app/workers/tasks.py`
- Test: `backend/tests/test_loose_ends_workers_rag.py`

**Exact Changes:**
1. `backend/app/rag/retriever.py`:
   - In `LiteLLMEmbeddingClient.aembed`: batch `texts` in chunks of `64` (preserving exact order) so large documents don't hit provider batch/token limits.
   - In `hybrid_retrieve_chunks`: add deterministic `.order_by(DocumentChunk.created_at.desc())` (or token-match count expression desc) before `.limit(...)` on `ilike_stmt`.
2. `backend/app/workers/tasks.py`:
   - Create helper `_create_worker_session_factory()` returning `(engine, session_factory)` using `create_async_engine(..., poolclass=NullPool)` and ALWAYS call `await engine.dispose()` in a `finally:` block before `asyncio.run()` returns.
   - Align `_ingest_document_async` with `api/v1/rag.py:ingest_document`:
     - Use `resolve_embedding_config` and pass `dimensions=1536` for Google Gemini embeddings.
     - Populate `embedding_model` and `search_vector=func.to_tsvector("simple", chunk.content)` on every `DocumentChunk`.
     - Catch embedding errors and fall back to `status = "indexed_fts"` (logging only `type(exc).__name__`).
     - Filter `KnowledgeDocument` update by both `tenant_id` and `workspace_id`, and set `doc.status = "failed"` on fatal errors in a committed transaction.
   - Align `_execute_workflow_bg` with `api/v1/executions.py`:
     - Filter `Workflow` and `ExecutionRun` queries by `workspace_id == workspace_id` as well as `tenant_id`.
     - Resolve node pool overlays via `await resolve_workflow_pool_nodes(db, worker_ctx, workflow.definition)`.
     - Raise explicit error when a referenced `api_key_id` is missing (instead of returning `None`).
     - Pass `get_checkpointer()` to `compile_workflow`.
     - Wrap `compiled.ainvoke(...)` in `try/except`, persisting `run.status = "failed"`, sanitized `run.error_message`, and `run.completed_at` in a committed transaction before re-raising.

**Verification:**
- Run `pytest backend/tests/test_loose_ends_workers_rag.py backend/tests/test_engine_rag.py backend/tests/test_rag_collections.py -v` — all pass.
- Commit with `git commit -m "fix: fix Celery NullPool lifecycle, RAG batching/FTS parity, and worker execution parity"`.

---

### Task 6: Frontend Schema Parity, API Client Hardening & Store Isolation

**Files:**
- Modify: `frontend/src/schemas/workflow.ts`
- Modify: `frontend/src/lib/api.ts`
- Modify: `frontend/src/stores/integrationsStore.ts`
- Modify: `frontend/src/stores/workflowStore.ts`
- Modify: `frontend/src/stores/knowledgeStore.ts`

**Exact Changes:**
1. `frontend/src/schemas/workflow.ts`:
   - Update `LLMConfigSchema` defaults to `provider: "deepseek"`, `model: "deepseek-chat"`, `max_tokens: z.number().int().min(1).max(128000).nullable().default(2048)` and `RouterNodeDataSchema` defaults to `provider: "deepseek"`, `model: "deepseek-chat"`.
   - Add `.superRefine((def, ctx) => { ... })` on `WorkflowDefinitionSchema` mirroring all 9 checks from `backend/app/schemas/workflow.py:210-257`: unique node IDs, exactly 1 `start`, `>= 1` `end`, unique edge IDs, edge `source`/`target` exist, no self-loops, no edge targeting `start`, no edge originating from `end`, every `supervisor.data.managed_agent_ids` entry exists in `nodes` and `!= supervisor.id`.
2. `frontend/src/lib/api.ts`:
   - In `parseError`: guard `if (err && typeof err === "object" && "detail" in err)` before accessing `err.detail`.
   - In `uploadKnowledgeDocument` (line 619): use `input.file.name.toLowerCase().endsWith(".pdf")`.
   - Add an internal `handleAuthStatus(status: number)` helper called by authenticated requests on `401` (and by `getMe()` on `401` or `404`) that calls `clearStoredToken()` and dispatches `window.dispatchEvent(new CustomEvent("auth:expired"))`.
   - In `streamDevWorkflowRun`: accept optional `signal?: AbortSignal` passed to `fetch`; normalize `\r\n` to `\n`; flush `decoder.decode()` and process any trailing buffered event after `done`; join multi-line `data:` lines with `\n`; wrap `JSON.parse` in `try/catch`; call `reader.releaseLock()` in `finally`.
3. `frontend/src/stores/integrationsStore.ts`:
   - Add `reset: () => void` clearing `apiKeys`, `mcpServers`, `oauthPresets`, `oauthConnections`, `toolsByServerId`, loading flags, `discoveringServerId`, and `error`.
   - Split `loadingOAuth` race into `loadingOAuthPresets` and `loadingOAuthConnections` (computing `loadingOAuth` as `loadingOAuthPresets || loadingOAuthConnections` for backwards compatibility).
4. `frontend/src/stores/workflowStore.ts`:
   - Add `timeoutSeconds: number`, `maxCostUsd: number | null`, `variables: Record<string, unknown>`, and `reset: () => void` (resets to `STARTER_WORKFLOW`, clears `LAST_WORKFLOW_STORAGE_KEY`).
   - Populate `timeoutSeconds`, `maxCostUsd`, `variables` in initial state, `createNewWorkflow`, `loadTemplateById`, `loadSavedWorkflow`, `loadDefinition`, and preserve them in `exportDefinition()`.
   - Set `isRunning: false` in `loadTemplateById`, `loadSavedWorkflow`, and `totalTokens: 0, totalCostUsd: 0, isRunning: false` in `loadDefinition`.
   - In both `deleteNode` and `onNodesChange` (when `remove` changes occur), strip removed node IDs from all remaining `supervisor` nodes' `data.managed_agent_ids` and clear `selectedNodeId` if removed.
   - Truncate generated edge IDs in `onConnect` (`e_${source.slice(0, 20)}_${target.slice(0, 20)}_${Date.now().toString(36)}`) so length is always `<= 64`.
5. `frontend/src/stores/knowledgeStore.ts`:
   - Track a module-level or store-level monotonic request ID in `fetchDocuments` so out-of-order responses are discarded.

**Verification:**
- Run `cd frontend && npx tsc --noEmit` — exit 0 with zero errors.
- Commit with `git commit -m "fix: sync Zod workflow schema, harden API/SSE client, and isolate frontend stores"`.

---

### Task 7: Frontend Canvas, Studio, Navigation & Auth State Sync Fixes

**Files:**
- Modify: `frontend/src/components/layout/TopNav.tsx`
- Modify: `frontend/src/app/page.tsx`
- Modify: `frontend/src/app/studio/[workflowId]/page.tsx`
- Modify: `frontend/src/app/runs/page.tsx`
- Modify: `frontend/src/app/auth/page.tsx`
- Modify: `frontend/src/app/knowledge/page.tsx`
- Modify: `frontend/src/components/canvas/WorkflowCanvas.tsx`

**Exact Changes:**
1. `frontend/src/components/layout/TopNav.tsx`:
   - In `handleSignOut`: call `useIntegrationsStore.getState().reset()`, `useWorkflowStore.getState().reset()`, `useNodePoolStore.getState().reset()`, `useKnowledgeStore.getState().reset()`, and `window.dispatchEvent(new CustomEvent("auth:changed"))`. Also listen for `"auth:expired"` to perform the same client-side cleanup.
   - Change `void getMe().then(setUser)` to `void getMe().then(setUser).catch(() => setUser(null))`.
   - In `handleSelectWorkflow(id)`: if `isDirty` is true, prompt via `ConfirmModal` before navigating.
2. `frontend/src/app/page.tsx`: Subscribe to `"auth:changed"` and `"auth:expired"` window events to refresh `signedIn` and `savedWorkflows`.
3. `frontend/src/app/studio/[workflowId]/page.tsx`:
   - Add `let cancelled = false` cleanup guard in the workflow-loading `useEffect`.
   - Skip redundant `getWorkflowById` fetch when `useWorkflowStore.getState().activeWorkflowId === wfId && !useWorkflowStore.getState().isDirty`.
   - On fetch failure, redirect `router.replace("/studio/starter")` instead of silently loading `starter` while keeping a UUID URL.
4. `frontend/src/app/runs/page.tsx`: Display `err instanceof Error ? err.message : "Failed to load execution runs."` instead of hardcoded `:8000` message.
5. `frontend/src/app/auth/page.tsx`: Replace `placeholder="Mustafa Esgunoglu"` with `placeholder="Jane Doe"`.
6. `frontend/src/app/knowledge/page.tsx`: In `handleConfirmDelete` for collections, clear `uploadTargetCollectionId` if it equals the deleted `col.id`.
7. `frontend/src/components/canvas/WorkflowCanvas.tsx`:
   - In `handleLiveRun`: if `isSaved && isDirty`, auto-save via `persistWorkflow(false)` before `executeWorkflowOnBackend` (aborting if save fails). Pass an `AbortController.signal` to `streamDevWorkflowRun` and abort on reset/unmount/workflow change.
   - In `handleLiveRun` and `handleApprovalDecision`: check `status === "waiting_for_approval" && interrupt_payload` (re-opening the approval modal for multi-gate workflows), check `status === "failed"` (showing `kind: "err"` toast), and respect `step.status` / rejection status rather than unconditionally marking nodes `"completed"`.
   - In `handleValidateJson`: only show the offline Zod-only fallback toast on network errors (`err instanceof TypeError`); for HTTP validation errors, show `setToast({ kind: "err", text: err.message })`.
   - In `handleDryRunPreview`: guard with a ref-based cancellation token cleared on reset, workflow change, and unmount.
   - Reset local run state (`liveOutput`, `liveArtifacts`, `attachments`, `pendingApproval`) when `activeWorkflowId` changes (and on new workflow reset).

**Verification:**
- Run `cd frontend && npx tsc --noEmit` — exit 0 with zero errors.
- Commit with `git commit -m "fix: fix sign-out state leak, canvas run/HITL sync, validation errors, and page races"`.

---

### Task 8: Frontend Inspector, Modals & Copilot OAuth Polish + Full Verification

**Files:**
- Modify: `frontend/src/components/panels/InspectorOAuthSection.tsx`
- Modify: `frontend/src/components/copilot/GoogleCalendarConnect.tsx`
- Modify: `frontend/src/components/panels/PoolNodeModal.tsx`
- Modify: `frontend/src/components/panels/NodeInspector.tsx`
- Modify: `frontend/src/components/panels/InspectorApiToolsSection.tsx`
- Modify: `frontend/src/components/panels/InspectorMcpSection.tsx`

**Exact Changes:**
1. `frontend/src/components/panels/InspectorOAuthSection.tsx`: Open `window.open("about:blank", ...)` synchronously inside `handleAuthorize` before awaiting `startOAuthAuthorize`, pass `${window.location.origin}/oauth/complete` as `returnTo`, and listen to `BroadcastChannel(OAUTH_COMPLETE_CHANNEL)` + `window.focus` (with popup-close cleanup) to refresh `fetchOAuthConnections()`.
2. `frontend/src/components/copilot/GoogleCalendarConnect.tsx`: Store the opened popup `Window` ref; in the focus/poll listener, clear `pendingId` (after one final `check()`) once `popup.closed` is true.
3. `frontend/src/components/panels/PoolNodeModal.tsx`: Trim and validate non-empty `systemPrompt` before saving (showing inline error or fallback); add `<option value="custom">{PROVIDER_LABELS.custom}</option>` to the Provider `<select>`.
4. `frontend/src/components/panels/NodeInspector.tsx`: Hide the duplicate generic `Operation Name` text input when `tool_kind === "image"`, initialize `operation_name: "generate"` when switching `tool_kind` to `"image"`, and clear `openApiPreviewTools` / `openApiPreviewError` when `openapi_spec_url` or `tool_kind` changes.
5. `frontend/src/components/panels/InspectorApiToolsSection.tsx`: Clear `previewToolsById[rowId]` & `previewErrorById[rowId]` when `spec_url` changes, and eliminate render-phase ref mutation of `openApiRowIdsRef`/`httpRowIdsRef`.
6. `frontend/src/components/panels/InspectorMcpSection.tsx`: Add a "Clear" button in single-server mode and clear `operation_name` (`null`) when `selectedServerId` changes.

**Final Whole-Repo Verification:**
- Backend: `cd backend && .\.venv\Scripts\pytest.exe -v` — all existing 256 + new regression tests pass, 0 failures, 0 Starlette deprecation warnings.
- Frontend: `cd frontend && npx tsc --noEmit && npm run build` — exit 0 with zero errors.
- Commit with `git commit -m "fix: polish Inspector OAuth/MCP/OpenAPI state, PoolNodeModal, and popup cleanup"`.

---

## Re-plan if:
- Any existing test reveals an intentional behavior that conflicts with a proposed fix (e.g., an existing test explicitly asserting `MemorySaver` internals or unauthenticated attachment parsing).
- `next build` fails due to pre-existing environment or dependency issues outside the modified files.
- A task's reviewer surfaces a structural cross-task conflict that cannot be resolved within the task's fix loop.
