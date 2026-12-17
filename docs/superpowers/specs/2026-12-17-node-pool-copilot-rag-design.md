# Design Document: Reusable Linked Node Pool & Persistent RAG-Aware AI Copilot

**Date:** 2026-12-17  
**Status:** Approved  

---

## 1. Intent & Why

Users design multiple multi-agent workflows that share recurring specialist nodes (e.g. a configured RAG Researcher, a specific MCP Action Agent, a Triage Supervisor, or a Human Approval gate). Today:
- The left panel (`NodePalette.tsx`) only offers 7 blank primitive templates; configured nodes cannot be saved, edited in one place, or shared across workflows.
- Every workflow embeds its own isolated copy of node configs inside `workflows.definition` JSONB.
- The AI Copilot (`copilot.py`) has zero memory of existing workflows or reusable nodes, so it regenerates everything from scratch on every prompt.

We are building:
1. A **tenant-scoped Reusable Node Pool** with **live-linked references** across workflows, plus clear **impact visibility** whenever a shared node is edited or deleted.
2. A **persistent RAG Catalog** stored in PostgreSQL (`pgvector` + full-text search) that indexes every pool node and workflow so the AI Copilot retains full awareness across app restarts.
3. A **reuse-first AI Copilot** that recommends an existing workflow when one already solves the user's request, or builds a new workflow by pulling and linking matching nodes from the pool.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- Save any configured reusable node (`supervisor`, `agent`, `tool`, `router`, `human_approval`) to the workspace's Node Pool from the Inspector or directly from the left panel.
- Browse, search, edit, delete, and drag/click pool nodes onto any workflow canvas from the left panel.
- **Live-linked sharing:** Canvas nodes linked via `pool_node_id` reflect the pool node's live configuration when workflows are loaded and executed.
- **Clear impact awareness:** Show where a pool node is used (count + workflow names) on the node card, in the Inspector, and in pool edit/delete flows; provide one-click **Unlink (Detach to local copy)** so users never accidentally mutate other workflows.
- **Persistent Copilot RAG:** Persist catalog summaries & embeddings/FTS vectors in PostgreSQL so restarting the app preserves full awareness; backfill any unindexed existing workflows/pool nodes automatically.
- **Copilot reuse decisions:** Copilot can either suggest reusing an existing workflow (`reuse_workflow`) or generate a workflow (`generate_workflow`) that links existing pool nodes via `pool_node_id`.

### Non-Goals
- Pooling `start` or `end` nodes (they are graph boundary primitives, not reusable specialists).
- Cross-tenant / global marketplace sharing of pool nodes (strictly tenant + workspace scoped).
- Background LLM-generated summaries on every save (deterministic rich summaries avoid extra LLM cost and latency).
- Installing local embedding models or external vector databases (violates `<1 GB RAM` constraint).

### Anti-Goals (Failure Conditions)
- Silent cross-workflow breakage: editing a shared pool node without clearly warning the user which workflows are affected.
- Breaking existing workflows when a pool node is deleted (must gracefully detach to local snapshots).
- Failing in DeepSeek-only environments where no embedding API key is configured (must seamlessly fall back to PostgreSQL FTS + keyword matching).
- Polluting user document RAG (`knowledge_documents` / `document_chunks`) with workflow/pool metadata.
- Weakening multi-tenant isolation (every new table MUST have `tenant_id`, `workspace_id`, and PostgreSQL RLS policies).

---

## 3. Architectural Constraints (from `AGENTS.md`)

1. **Strict Multi-Tenant RLS:** Every new table (`node_pool`, `workflow_node_usages`, `catalog_entries`) MUST inherit `TenantScopedMixin` (`tenant_id`, `workspace_id`), be added to `RLS_PROTECTED_TABLES`, and have `ENABLE` + `FORCE ROW LEVEL SECURITY` in Alembic migration `0002`.
2. **Low-RAM (<1 GB):** Use PostgreSQL 16 + `pgvector` + built-in PostgreSQL `tsvector` FTS only. API embeddings via LiteLLM when an embedding key exists; zero local ML models.
3. **Single Source of Truth (`WorkflowDefinition`):** Backend Pydantic (`backend/app/schemas/workflow.py`) and frontend Zod (`frontend/src/schemas/workflow.ts`) MUST stay 1-to-1 aligned.
4. **Zero Plaintext Secrets:** Pool nodes store only `api_key_id` / `mcp_server_id` UUID references, never raw keys or headers.
5. **Execution Safety:** `recursion_limit` (1–50) and token/cost tracking remain strictly enforced.

---

## 4. Detailed Design & Decisions

### 4.1 Database Schema & RLS (`0002_node_pool_and_catalog.py`)
1. **`node_pool`**: `id`, `tenant_id`, `workspace_id`, `node_type` (`supervisor|agent|tool|router|human_approval`), `name`, `description`, `config` (JSONB), `tags` (JSONB `list[str]`), `version` (int), timestamps.
2. **`workflow_node_usages`**: `id`, `tenant_id`, `workspace_id`, `workflow_id` (FK CASCADE), `pool_node_id` (FK CASCADE), `canvas_node_id` (str), unique `(workflow_id, canvas_node_id)`, timestamps. Synced atomically on workflow create/update.
3. **`catalog_entries`**: `id`, `tenant_id`, `workspace_id`, `entity_type` (`pool_node|workflow`), `entity_id` (UUID), `title`, `summary_text`, `metadata_json`, `content_hash`, `embedding` (`Vector(1536)` nullable), `embedding_model` (`String(120)` nullable), `search_vector` (`TSVECTOR` nullable), timestamps. Unique `(tenant_id, workspace_id, entity_type, entity_id)`, GIN index on `search_vector`.

### 4.2 Canonical `WorkflowDefinition` Extension & Live Resolution
- Add optional `pool_node_id: UUID | None = None` to `_BaseNode` (Pydantic) and every node variant (Zod).
- `resolve_workflow_pool_nodes(db, ctx, definition)` overlays live `node_pool.config` onto linked nodes, preserving graph-local `managed_agent_ids` on `supervisor`. If pool node no longer exists or type mismatches, clears `pool_node_id = None` and keeps snapshot `data`.
- Called on `GET /workflows`, `GET /workflows/{id}`, and before `compile_workflow` in `executions.py`.
- `DELETE /node-pool/{id}` materializes current pool config into `node.data` and sets `pool_node_id = None` on all referencing workflows in the same DB transaction before deleting.

### 4.3 Node Pool REST API (`/api/v1/node-pool`)
- `GET /api/v1/node-pool?q=&node_type=` → list with `usage_count` and `used_in_workflows: [{id, name}]`.
- `POST /api/v1/node-pool` → validates `config` against `*NodeData`, strips `managed_agent_ids` on supervisors, inserts `NodePool`, upserts `CatalogEntry`.
- `GET /api/v1/node-pool/{pool_node_id}` → returns pool node + `used_in_workflows`.
- `PATCH /api/v1/node-pool/{pool_node_id}` → updates fields, increments `version`, upserts `CatalogEntry`, returns updated node + `used_in_workflows`.
- `DELETE /api/v1/node-pool/{pool_node_id}` → detaches referencing workflows, deletes `CatalogEntry` and `NodePool`.

### 4.4 Persistent Copilot RAG Catalog (`backend/app/rag/catalog.py`)
- Deterministic summary builders for `pool_node` and `workflow`.
- `resolve_embedding_config` chooses OpenAI `text-embedding-3-small` (`dimensions=None`), Google `gemini/gemini-embedding-001` (`dimensions=1536`), or `None` (DeepSeek-only). `catalog_entries.embedding_model` detects stale embeddings when provider changes.
- `search_vector` (`to_tsvector('simple', ...)`) is always populated; embedding errors are caught & logged without blocking saves.
- `ensure_catalog_synced(db, ctx)` backfills missing entries on demand + startup backfill.
- `search_catalog`: pgvector cosine (matching `embedding_model`) + `ts_rank` RRF when embeddings exist; `ts_rank` + `ILIKE` fallback otherwise; small-catalog guarantee (`<=15` workflows / `<=20` pool nodes).

### 4.5 Reuse-First AI Copilot (`copilot.py` & `api/v1/copilot.py`)
- `CopilotGenerateRequest`: adds `force_new: bool = False` and `current_workflow_id: UUID | None = None` (excluded from `reuse_workflow` candidates).
- Returns `action: "reuse_workflow"` (`reused_workflow`) or `action: "generate_workflow"` (`workflow` + `reused_pool_nodes`).

### 4.6 Frontend Studio UX
- `NodePalette.tsx`: Primitives + Node Pool tabs, search/filter, usage pills, drag/click, Edit/Delete modals.
- `WorkflowNodeCard.tsx`: Compact `Pool` badge when `pool_node_id` is set.
- `NodeInspector.tsx`: Locked read-only fields while linked + Impact Warning Banner + "Edit Pool Node" modal + "Unlink (Local Copy)"; "Save to Node Pool" for unlinked reusable nodes.
- `CopilotPanel.tsx`: Only sends `existing_workflow` when canvas is non-blank; renders `reuse_workflow` suggestion card ("Open Workflow" / "Create New Anyway") and `reused_pool_nodes` chips.
