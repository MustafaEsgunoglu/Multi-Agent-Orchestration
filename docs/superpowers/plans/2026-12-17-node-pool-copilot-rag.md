# Reusable Linked Node Pool & Persistent RAG-Aware AI Copilot — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task.

**Goal:** Enable users to save, edit, delete, and share live-linked nodes across workflows from a tenant-scoped Node Pool in the left Studio panel with clear cross-workflow impact warnings, and give the AI Copilot persistent PostgreSQL hybrid RAG awareness (`pgvector` + FTS) over all pool nodes and workflows so it recommends reusing existing workflows or pulls matching pool nodes when generating new ones.

**Architecture:** Add three RLS-protected tables (`node_pool`, `workflow_node_usages`, `catalog_entries`), extend `WorkflowDefinition` (Pydantic + Zod) with optional `pool_node_id`, resolve live pool configs on workflow load and LangGraph compilation, detach referencing workflows safely on pool node deletion, index deterministic summaries into `catalog_entries` with hybrid `pgvector` + PostgreSQL FTS retrieval, and upgrade Copilot + Studio UI.

**Tech Stack:** FastAPI, SQLAlchemy 2.0 (async), Alembic, PostgreSQL 16 + pgvector + `tsvector`, Pydantic v2, LiteLLM, Next.js 15, TypeScript (strict), Zustand, Zod, React Flow (`@xyflow/react`), Tailwind CSS.

**Spec:** `docs/superpowers/specs/2026-12-17-node-pool-copilot-rag-design.md`

## Global Constraints
- **Strict Multi-Tenant RLS:** Every new table (`node_pool`, `workflow_node_usages`, `catalog_entries`) MUST inherit `TenantScopedMixin` (`tenant_id`, `workspace_id`), be listed in `RLS_PROTECTED_TABLES`, and have `ENABLE` + `FORCE ROW LEVEL SECURITY` in Alembic migration `0002`. Every query MUST filter by `tenant_id == ctx.tenant_id` and `workspace_id == ctx.workspace_id`.
- **Low-RAM (<1 GB):** No local ML/embedding models or extra databases. Use PostgreSQL `pgvector` + `tsvector` FTS and LiteLLM API embeddings only when an embedding key is configured.
- **Single Source of Truth:** `backend/app/schemas/workflow.py` and `frontend/src/schemas/workflow.ts` MUST stay 1-to-1 aligned.
- **Zero Plaintext Secrets:** Pool nodes store only `api_key_id` / `mcp_server_id` UUIDs.
- **Reusable Node Types Only:** `PoolNodeType = Literal["supervisor", "agent", "tool", "router", "human_approval"]` (`start` and `end` are excluded from pooling).
- **Windows PowerShell 5.1:** Use `backend\.venv\Scripts\pytest.exe` for backend tests and `npm run ...` in `frontend/` (no `&&` chaining in PowerShell 5.1; use `;`).

## Review Focus (Must Be Covered by Tests)
1. **Cross-workflow mutation safety:** Linked nodes in `NodeInspector` are read-only while linked; editing goes through `PoolNodeModal` showing all affected workflow names, or user clicks Unlink.
2. **Safe delete of shared pool node:** `DELETE /api/v1/node-pool/{id}` materializes the pool config into referencing workflows' `definition` JSONB and clears `pool_node_id` atomically so no workflow breaks.
3. **DeepSeek-only fallback (no embedding key):** Catalog indexing and `search_catalog` succeed with zero errors using PostgreSQL FTS + `ILIKE` + small-catalog guarantee (<=15 workflows / <=20 pool nodes).
4. **Open-workflow reuse guard:** `CopilotGenerateRequest.current_workflow_id` is excluded from `reuse_workflow` candidates; `CopilotPanel` does not send `existing_workflow` when the canvas is blank (`nodes.length <= 2 && edges.length === 0`).
5. **Embedding model consistency:** `catalog_entries.embedding_model` tracks the embedding model (`text-embedding-3-small` or `gemini/gemini-embedding-001` with `dimensions=1536`); pgvector similarity only compares rows with matching `embedding_model` and re-embeds stale rows on sync.

---

### Task 1: Database Models, Settings & Alembic Migration (`0002_node_pool_and_catalog.py`)
**Files:**
- Modify: `backend/app/db/models.py`
- Modify: `backend/app/core/config.py`
- Create: `backend/app/db/alembic/versions/0002_node_pool_and_catalog.py`
- Modify: `backend/tests/test_api_and_rls.py`

**Interfaces:**
- Produces: SQLAlchemy models `NodePool`, `WorkflowNodeUsage`, `CatalogEntry` in `app.db.models`; `Settings.openai_api_key: str | None = None` in `app.core.config`; Alembic revision `"0002_node_pool_and_catalog"` (`down_revision = "0001_initial_schema_with_rls"`).

**Steps:**
1. Add tests in `backend/tests/test_api_and_rls.py` asserting `"node_pool"`, `"workflow_node_usages"`, `"catalog_entries"` are in `RLS_PROTECTED_TABLES`, that `NodePool`, `WorkflowNodeUsage`, `CatalogEntry` tables exist in `Base.metadata.tables` with expected columns (`embedding_model`, `search_vector`, `content_hash`, `version`), and `Settings().openai_api_key` defaults to `None`.
2. Run `backend\.venv\Scripts\pytest.exe backend\tests\test_api_and_rls.py -v` and verify the new assertions fail.
3. Implement `NodePool`, `WorkflowNodeUsage` (unique `(workflow_id, canvas_node_id)`), and `CatalogEntry` (unique `(tenant_id, workspace_id, entity_type, entity_id)`, `embedding: Mapped[list[float] | None] = mapped_column(Vector(1536), nullable=True)`, `embedding_model: Mapped[str | None] = mapped_column(String(120), nullable=True)`, `search_vector: Mapped[Any | None] = mapped_column(TSVECTOR, nullable=True)`) in `backend/app/db/models.py` and add all three table names to `RLS_PROTECTED_TABLES`. Add `openai_api_key: str | None = None` to `Settings` in `backend/app/core/config.py`.
4. Create `backend/app/db/alembic/versions/0002_node_pool_and_catalog.py` creating all 3 tables, indexes (including GIN index `ix_catalog_entries_search_vector` on `search_vector`), and running `build_rls_enable_sql` for the 3 new tables; implement matching `downgrade()`.
5. Run `backend\.venv\Scripts\pytest.exe backend\tests\test_api_and_rls.py -v` and verify PASS. Commit.

### Task 2: Canonical `WorkflowDefinition` (`pool_node_id`), Pool Schemas & Live Resolver
**Files:**
- Modify: `backend/app/schemas/workflow.py`
- Create: `backend/app/schemas/node_pool.py`
- Create: `backend/app/engine/pool_resolver.py`
- Create: `backend/tests/test_node_pool_resolver.py`

**Interfaces:**
- Consumes: `NodePool`, `WorkflowNodeUsage` from `app.db.models`.
- Produces:
  - `_BaseNode.pool_node_id: UUID | None = None` in `app.schemas.workflow`.
  - `PoolNodeType`, `PoolNodeCreateRequest`, `PoolNodeUpdateRequest`, `PoolNodeUsageInfo`, `PoolNodeResponse`, `validate_pool_node_config(node_type: PoolNodeType, config: dict[str, Any]) -> dict[str, Any]` in `app.schemas.node_pool`.
  - `resolve_workflow_pool_nodes(db: AsyncSession, ctx: TenantContext, definition: WorkflowDefinition | dict[str, Any]) -> WorkflowDefinition` and `sync_workflow_node_usages(db: AsyncSession, ctx: TenantContext, workflow_id: UUID, definition: WorkflowDefinition) -> None` in `app.engine.pool_resolver`.

**Steps:**
1. Write `backend/tests/test_node_pool_resolver.py` testing `pool_node_id` in `WorkflowDefinition`, `validate_pool_node_config` (all 5 reusable types, rejects `"start"`/`"end"`, strips `managed_agent_ids`), and `resolve_workflow_pool_nodes` (overlays config, preserves supervisor `managed_agent_ids`, clears missing/type-mismatched `pool_node_id`).
2. Run pytest on `test_node_pool_resolver.py` and verify failure.
3. Implement `pool_node_id` in `backend/app/schemas/workflow.py`, create `backend/app/schemas/node_pool.py`, and create `backend/app/engine/pool_resolver.py`.
4. Run `backend\.venv\Scripts\pytest.exe backend\tests\test_node_pool_resolver.py backend\tests\test_workflow_schema.py -v` and verify PASS. Commit.

### Task 3: Persistent Hybrid RAG Catalog Indexer & Retriever
**Files:**
- Modify: `backend/app/rag/retriever.py`
- Create: `backend/app/rag/catalog.py`
- Create: `backend/tests/test_catalog_rag.py`

**Interfaces:**
- Consumes: `NodePool`, `Workflow`, `CatalogEntry`, `ApiKey` from `app.db.models`; `decrypt_secret` from `app.core.crypto`; `get_settings` from `app.core.config`.
- Produces:
  - `LiteLLMEmbeddingClient.aembed(..., dimensions: int | None = None)` in `app.rag.retriever`.
  - `CatalogMatch`, `CatalogSearchResult`, `build_pool_node_summary`, `build_workflow_summary`, `resolve_embedding_config`, `upsert_pool_node_catalog`, `upsert_workflow_catalog`, `delete_catalog_entry`, `ensure_catalog_synced`, `search_catalog` in `app.rag.catalog`.

**Steps:**
1. Write `backend/tests/test_catalog_rag.py` testing summary builders, `content_hash` + `embedding_model` re-embed logic, embedding failure resilience, `resolve_embedding_config`, and `search_catalog` fallback + `exclude_workflow_id` + small-catalog guarantee.
2. Run pytest on `test_catalog_rag.py` and verify failure.
3. Update `backend/app/rag/retriever.py` and implement `backend/app/rag/catalog.py`.
4. Run `backend\.venv\Scripts\pytest.exe backend\tests\test_catalog_rag.py -v` and verify PASS. Commit.

### Task 4: Node Pool CRUD API, Workflow/Execution Live Resolution & Catalog Hooks
**Files:**
- Create: `backend/app/api/v1/node_pool.py`
- Modify: `backend/app/api/v1/router.py`
- Modify: `backend/app/api/v1/workflows.py`
- Modify: `backend/app/api/v1/executions.py`
- Modify: `backend/app/main.py`
- Create: `backend/tests/test_node_pool_api.py`

**Steps:**
1. Write `backend/tests/test_node_pool_api.py` covering auth guard, CRUD + catalog hooks + detach-on-delete, and workflow/execution live resolution.
2. Run pytest on `test_node_pool_api.py` and verify failure.
3. Implement `backend/app/api/v1/node_pool.py`, register in `router.py`, wire `workflows.py`, `executions.py`, and add best-effort startup backfill in `main.py` lifespan.
4. Run `backend\.venv\Scripts\pytest.exe backend\tests\test_node_pool_api.py backend\tests\test_api_and_rls.py -v` and verify PASS. Commit.

### Task 5: Reuse-First, Pool-Aware AI Copilot Engine & Endpoint
**Files:**
- Modify: `backend/app/engine/copilot.py`
- Modify: `backend/app/api/v1/copilot.py`
- Modify: `backend/tests/test_phase3_rag_mcp_copilot.py`
- Create: `backend/tests/test_copilot_rag_reuse.py`

**Steps:**
1. Write `backend/tests/test_copilot_rag_reuse.py` testing `reuse_workflow`, self-healing on hallucinated IDs / `force_new=True`, `generate_workflow` with `reused_pool_nodes` hydration, and `exclude_workflow_id`.
2. Run pytest on `test_copilot_rag_reuse.py` and verify failure.
3. Update `backend/app/engine/copilot.py` and `backend/app/api/v1/copilot.py`.
4. Run `backend\.venv\Scripts\pytest.exe backend\tests -v` and verify ALL backend tests pass. Commit.

### Task 6: Frontend Schemas, API Client & Zustand Stores
**Files:**
- Modify: `frontend/src/schemas/workflow.ts`
- Modify: `frontend/src/lib/api.ts`
- Create: `frontend/src/stores/nodePoolStore.ts`
- Modify: `frontend/src/stores/workflowStore.ts`

**Steps:**
1. Update `frontend/src/schemas/workflow.ts` with `pool_node_id`.
2. Update `frontend/src/lib/api.ts` with Node Pool CRUD & updated Copilot types/requests.
3. Create `frontend/src/stores/nodePoolStore.ts` and extend `frontend/src/stores/workflowStore.ts`.
4. Run `npm run typecheck` inside `frontend/` and verify 0 errors. Commit.

### Task 7: Frontend Left Panel Node Pool, Impact Modals & Canvas Linked Badge
**Files:**
- Modify: `frontend/src/components/canvas/nodeMeta.ts`
- Create: `frontend/src/components/panels/PoolNodeModal.tsx`
- Modify: `frontend/src/components/canvas/NodePalette.tsx`
- Modify: `frontend/src/components/canvas/WorkflowCanvas.tsx`
- Modify: `frontend/src/components/canvas/WorkflowNodeCard.tsx`

**Steps:**
1. Add `DND_POOL_NODE_MIME` and `REUSABLE_NODE_TYPES` to `nodeMeta.ts`.
2. Create `PoolNodeModal.tsx` (`edit` + `delete` with affected workflow warnings).
3. Update `NodePalette.tsx` with Primitives / Node Pool tabs, search, filter, drag/click, edit/delete.
4. Update `WorkflowCanvas.tsx` `handleDrop` for pool nodes and `WorkflowNodeCard.tsx` for `Pool` badge.
5. Run `npm run typecheck` and `npm run lint` in `frontend/` and verify PASS. Commit.

### Task 8: Frontend Linked Node Inspector, Studio Pool Hydration & Reuse-First Copilot Panel
**Files:**
- Modify: `frontend/src/app/studio/[workflowId]/page.tsx`
- Modify: `frontend/src/components/panels/NodeInspector.tsx`
- Modify: `frontend/src/components/copilot/CopilotPanel.tsx`

**Steps:**
1. Update `studio/[workflowId]/page.tsx` to fetch pool on mount and on `"workflow:saved"`.
2. Update `NodeInspector.tsx` with "Save to Node Pool", locked linked-node view, Impact Warning Banner, "Edit Pool Node", and "Unlink (Local Copy)".
3. Update `CopilotPanel.tsx` with blank-canvas `existing_workflow` guard, `current_workflow_id`, `reuse_workflow` suggestion card, and `reused_pool_nodes` badges.
4. Run full backend pytest + frontend `typecheck`, `lint`, `build`. Commit.
