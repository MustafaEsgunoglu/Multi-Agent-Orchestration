# Design Document: Workspace Knowledge Base, Collection-Based Agent Authorization & Live RAG Execution

**Date:** 2026-12-19  
**Status:** Approved  

---

## 1. Intent & Why

The platform already has a tenant-scoped backend RAG pipeline (`backend/app/api/v1/rag.py`, `backend/app/rag/parser.py`, `chunker.py`, `retriever.py`) and workflow schema flags (`rag_enabled`, `rag_top_k`, `tool_kind="rag"`), but three critical pieces are missing:
1. There is no **Workspace Knowledge Base UI** to organize, upload, move, delete, or test-search documents.
2. There is no **collection-based agent authorization** — every agent with RAG enabled would either see all documents or none, risking both data leakage across domain specialists (e.g. HR/finance vs. support) and irrelevant retrieval noise.
3. The **LangGraph execution engine** (`backend/app/engine/nodes.py` and `executions.py`) does not yet execute RAG retrieval when an `AgentNode(rag_enabled=True)` or `ToolNode(tool_kind="rag")` runs.

We are building:
1. **Knowledge Collections** (`knowledge_collections` with PostgreSQL RLS) to group documents into logical access boundaries.
2. **DB-level pre-filtered hybrid RAG** (pgvector cosine + PostgreSQL `tsvector` FTS + `ILIKE` fallback via RRF) that enforces `collection_id IN (:allowed_ids)` strictly in SQL `WHERE` clauses — never via system prompt instructions.
3. **Live LangGraph RAG wiring** for both `AgentNode` and `ToolNode(tool_kind="rag")`.
4. **Workspace Knowledge Base UI (`/knowledge`)** and **Authorized Collections** selectors in `NodeInspector` and `PoolNodeModal`.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- Create, edit, list (with `document_count`), and delete tenant-scoped `KnowledgeCollection` records.
- Upload PDF/TXT/MD documents (max 10 MB) into a collection (or uncategorized), move documents between collections, delete documents, and run live test searches with collection filtering.
- Support both embedding-enabled environments (OpenAI / Google via LiteLLM + `pgvector` cosine + FTS RRF) and DeepSeek-only environments (PostgreSQL `tsvector` FTS + safe `ILIKE` fallback) without failing.
- Wire `rag_collection_ids` into `WorkflowDefinition` (Pydantic + Zod), `NodePool` configs, `NodeInspector`, `PoolNodeModal`, `AgentNode` runtime, and `ToolNode(tool_kind="rag")` runtime.
- Preserve backwards compatibility: when `rag_collection_ids` is empty on an `AgentNode(rag_enabled=True)` or `ToolNode(tool_kind="rag")`, search spans all workspace documents; when non-empty, SQL strictly restricts results to those collections.

### Non-Goals
- End-user / runtime role-based document filtering (ABAC, e.g. student vs. faculty role on WhatsApp/Telegram) — deferred to a later phase.
- Uploading PDFs inside the AI Copilot chat panel (SOP-to-Workflow) — deferred.
- GraphRAG entity/relationship indexing — will build on top of this same Knowledge Base & collection pipeline later.
- Local ML/OCR/embedding models (violates `<1 GB RAM` constraint).

### Anti-Goals (Failure Conditions)
- Enforcing document authorization only in LLM system prompts instead of SQL `WHERE` clauses.
- Returning chunks from Collection B when an agent or search request is restricted to Collection A.
- Breaking DeepSeek-only workspaces where no embedding API key is configured.
- Weakening multi-tenant isolation (`knowledge_collections` MUST have `tenant_id`, `workspace_id`, and `ENABLE` + `FORCE ROW LEVEL SECURITY`).

---

## 3. Architectural Constraints (from `AGENTS.md`)

1. **Strict Multi-Tenant RLS:** `knowledge_collections` MUST inherit `TenantScopedMixin`, include `tenant_id` and `workspace_id` indexes, and enable/force RLS via `build_rls_enable_sql("knowledge_collections")`.
2. **Low-RAM (<1 GB):** PostgreSQL 16 + `pgvector` + `tsvector` FTS + PyMuPDF (`fitz`) + API embeddings via LiteLLM only.
3. **Single Source of Truth (`WorkflowDefinition`):** `backend/app/schemas/workflow.py` (Pydantic v2) and `frontend/src/schemas/workflow.ts` (Zod) MUST stay 1-to-1 aligned.
4. **Zero Plaintext Secrets:** Reuse `resolve_embedding_config` and `decrypt_secret` strictly in memory.
5. **Execution Safety:** Existing `recursion_limit` and `max_cost_usd` guardrails remain enforced.

---

## 4. Detailed Design & Decisions

### 4.1 Database Schema & RLS (`0003_knowledge_collections_and_fts.py`)
- New table `knowledge_collections`:
  - `id`, `tenant_id`, `workspace_id`, `name` (`String(120)`), `description` (`Text`, nullable), `color` (`String(24)`, default `"sky"`), `created_at`, `updated_at`.
  - Unique constraint `uq_knowledge_collections_scope_name` on `(tenant_id, workspace_id, name)`.
  - Indexes on `tenant_id`, `workspace_id`.
  - PostgreSQL RLS: `ENABLE` + `FORCE ROW LEVEL SECURITY` using `build_rls_enable_sql("knowledge_collections")`.
- Alter `knowledge_documents`:
  - Add nullable `collection_id` UUID FK → `knowledge_collections.id` (`ON DELETE SET NULL`), indexed.
- Alter `document_chunks`:
  - Add nullable `embedding_model` (`String(120)`).
  - Add nullable `search_vector` (`TSVECTOR`) with GIN index `ix_document_chunks_search_vector`.
  - Backfill existing rows with `to_tsvector('simple', coalesce(content, ''))`.

### 4.2 Authorization Semantics (Pre-Filtering)
- `AgentNodeData`: add `rag_collection_ids: list[UUID] = []`.
- `ToolNodeData`: add `rag_collection_ids: list[UUID] = []`, `rag_top_k: int = 5`.
- When `collection_ids` is non-empty, ALL retrieval paths (vector, FTS, ILIKE) apply `KnowledgeDocument.collection_id.in_(collection_ids)` in SQL `WHERE`.
- When `collection_ids` is empty, retrieval searches across all documents in the authenticated `(tenant_id, workspace_id)`.

### 4.3 Backend REST API (`/api/v1/rag`)
- `GET /rag/collections` → list with `document_count`.
- `POST /rag/collections` → create (`409` on duplicate name in workspace).
- `PATCH /rag/collections/{collection_id}` → update `name`/`description`/`color`.
- `DELETE /rag/collections/{collection_id}` → delete collection (documents remain uncategorized with `collection_id = NULL`).
- `POST /rag/documents` → accepts optional `collection_id`, validates workspace ownership (`404` otherwise), enforces 10 MB max decoded payload (`413`), auto-resolves embedding config via `resolve_embedding_config(db, ctx)` when `api_key_id` is omitted, populates `search_vector` & `embedding_model`, falls back gracefully to `status="indexed_fts"` on missing/failed embeddings.
- `GET /rag/documents` → supports `?collection_id=` and `?uncategorized=true`.
- `PATCH /rag/documents/{document_id}` → move document to another collection or uncategorized (`null`).
- `DELETE /rag/documents/{document_id}` → delete document (cascades chunks).
- `POST /rag/search` → accepts `collection_ids: list[UUID]`, runs `hybrid_retrieve_chunks`, returns `RagSearchHit` including `collection_id`.

### 4.4 LangGraph Engine Wiring (`nodes.py`, `executions.py`)
- Add `RagRetriever = Callable[[str, int, list[UUID]], Awaitable[list[RetrievedChunk]]]` and `rag_retriever: RagRetriever | None = None` on `ExecutionRuntime`.
- `build_agent_node`: when `rag_enabled=True` and `rag_retriever` is set, retrieves `top_k` chunks scoped to `rag_collection_ids`, appends formatted `[Source: filename (chunk i)]` context block to system message, records `rag_chunks_retrieved` in step metrics.
- `build_tool_node`: when `tool_kind == "rag"` and `tool_executor is None` and `rag_retriever is not None`, retrieves chunks scoped to `rag_collection_ids` and returns structured `{"tool_kind": "rag", "chunks": [...], "output": formatted_text}`.
- `executions.py`: inject `_make_rag_retriever(db, ctx)` into all `ExecutionRuntime(...)` instances.

### 4.5 Frontend UX
- `TopNav.tsx`: add **Knowledge Base** link (`/knowledge`).
- `/knowledge` page: dark-mode Studio design with left Collections sidebar, document upload dropzone (`.pdf`, `.txt`, `.md`, max 10 MB), document list with inline collection reassignment & status badges, and a Live RAG Search Tester panel.
- `NodeInspector.tsx` & `PoolNodeModal.tsx`: show **Authorized Collections** multi-select checkboxes for `Agent` (`rag_enabled=True`) and `Tool` (`tool_kind="rag"`).

---

## 5. Approaches Considered

1. **Direct document ID allowlist (`rag_document_ids`):** Rejected as primary model because uploading a new version of a policy PDF would require updating every referencing agent.
2. **Collection-based authorization (`KnowledgeCollection` + `rag_collection_ids`) — Selected:** Clean folder boundary, zero-config inheritance when new documents are added to a collection, and clean future foundation for per-collection GraphRAG and ABAC.
3. **End-user runtime role filtering (ABAC):** Deferred to next phase; cleanly layers onto collections later with an `access_level` column.
