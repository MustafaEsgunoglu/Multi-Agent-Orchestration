# Implementation Plan: Workspace Knowledge Base, Collection-Based Agent Authorization & Live RAG Execution

**Spec:** `docs/superpowers/specs/2026-12-19-knowledge-base-collections-rag-design.md`  
**Date:** 2026-12-19  

## Global Constraints (Binding on Every Task)
- Strict multi-tenant isolation: every new table (`knowledge_collections`) inherits `TenantScopedMixin`, indexes `tenant_id` and `workspace_id`, and enables + forces PostgreSQL RLS via `build_rls_enable_sql`.
- Low-RAM (<1 GB): PostgreSQL 16 + `pgvector` + `tsvector` FTS + PyMuPDF (`fitz`) + API embeddings via LiteLLM only. Zero local ML models.
- Single Source of Truth (`WorkflowDefinition`): `backend/app/schemas/workflow.py` and `frontend/src/schemas/workflow.ts` stay 1-to-1 aligned.
- Zero plaintext secrets: decrypt API keys only in memory via `decrypt_secret`.
- Collection authorization MUST be enforced via SQL `WHERE` pre-filtering (`KnowledgeDocument.collection_id.in_(collection_ids)`) across vector, FTS, and ILIKE paths.
- Backwards compatibility: empty `rag_collection_ids` searches all workspace documents; non-empty restricts strictly to those collections.
- DeepSeek-only environments (no embedding API key) MUST work cleanly via PostgreSQL FTS + ILIKE fallback.

---

## Task 1: Backend DB Model & Alembic Migration (`knowledge_collections` + FTS)
**Files:**
- `backend/app/db/models.py`
- `backend/app/db/alembic/versions/0003_knowledge_collections_and_fts.py`
- Update any existing test asserting `RLS_PROTECTED_TABLES` (e.g. `backend/tests/test_api_and_rls.py`) if present.

**Requirements:**
1. Add `KnowledgeCollection(TenantScopedMixin, Base)` (`__tablename__ = "knowledge_collections"`):
   - `name: Mapped[str] = mapped_column(String(120), nullable=False)`
   - `description: Mapped[str | None] = mapped_column(Text, nullable=True)`
   - `color: Mapped[str] = mapped_column(String(24), nullable=False, default="sky")`
   - `UniqueConstraint("tenant_id", "workspace_id", "name", name="uq_knowledge_collections_scope_name")`
2. On `KnowledgeDocument`: add `collection_id: Mapped[UUID | None]` FK → `knowledge_collections.id` (`ondelete="SET NULL"`), `nullable=True`, `index=True`.
3. On `DocumentChunk`: add `embedding_model: Mapped[str | None]` (`String(120)`, `nullable=True`) and `search_vector: Mapped[Any | None]` (`TSVECTOR`, `nullable=True`).
4. Create migration `0003_knowledge_collections_and_fts.py` (`revision = "0003_knowledge_collections_and_fts"`, `down_revision = "0002_node_pool_and_catalog"`):
   - Create `knowledge_collections` with indexes on `tenant_id`, `workspace_id`, unique constraint `uq_knowledge_collections_scope_name`.
   - Enable + Force RLS on `knowledge_collections` via `build_rls_enable_sql("knowledge_collections")`.
   - Add `collection_id` column + FK (`ondelete="SET NULL"`) + index on `knowledge_documents`.
   - Add `embedding_model` and `search_vector` (`TSVECTOR`) + GIN index `ix_document_chunks_search_vector` on `document_chunks`.
   - Backfill existing `document_chunks.search_vector = to_tsvector('simple', coalesce(content, ''))`.
   - Clean `downgrade()`.
5. Run existing DB/RLS pytest tests + `ruff check app tests`. Commit changes cleanly.

---

## Task 2: Canonical Schema, Hybrid Scoped RAG Retriever & REST API
**Files:**
- `backend/app/schemas/workflow.py`
- `backend/app/rag/retriever.py`
- `backend/app/api/v1/rag.py`
- `backend/tests/test_rag_collections.py` (new)

**Requirements:**
1. `backend/app/schemas/workflow.py`:
   - `AgentNodeData`: add `rag_collection_ids: list[UUID] = Field(default_factory=list)`.
   - `ToolNodeData`: add `rag_collection_ids: list[UUID] = Field(default_factory=list)` and `rag_top_k: int = Field(default=5, ge=1, le=20)`.
2. `backend/app/rag/retriever.py`:
   - Extend `RetrievedChunk` with `collection_id: UUID | None = None`.
   - Update `retrieve_similar_chunks(..., collection_ids: list[UUID] | None = None, embedding_model: str | None = None)` with strict SQL `WHERE`:
     - Always filter `DocumentChunk.tenant_id == tenant_id`, `DocumentChunk.workspace_id == workspace_id`.
     - If `collection_ids` non-empty: add `KnowledgeDocument.collection_id.in_(collection_ids)`.
     - If `embedding_model` provided: filter `DocumentChunk.embedding_model == embedding_model`.
   - Add `hybrid_retrieve_chunks(db, *, tenant_id, workspace_id, query, top_k=5, collection_ids=None, api_key=None, embedding_model=None, embedding_dimensions=None, embedding_client=None) -> list[RetrievedChunk]`:
     - Vector cosine similarity when query vector is obtained (catch embedding errors, log warning, fall back cleanly).
     - PostgreSQL FTS (`DocumentChunk.search_vector` / `plainto_tsquery('simple', query)`) + safe `ILIKE` token fallback when FTS yields fewer than `top_k`.
     - Combine vector + FTS via Reciprocal Rank Fusion (`RRF_K = 60`).
     - Enforce `KnowledgeDocument.collection_id.in_(collection_ids)` in SQL `WHERE` across ALL paths.
3. `backend/app/api/v1/rag.py`:
   - Collection CRUD: `GET /rag/collections` (with `document_count`), `POST /rag/collections` (`409` on duplicate name), `PATCH /rag/collections/{collection_id}`, `DELETE /rag/collections/{collection_id}`.
   - Document endpoints:
     - `DocumentIngestRequest`: add `collection_id: UUID | None = None` (validate workspace ownership → `404`), enforce max decoded size `10 * 1024 * 1024` bytes (`413`).
     - Auto-resolve embedding config via `resolve_embedding_config(db, ctx)` when `api_key_id` is omitted; catch embedding errors gracefully; always populate `search_vector = func.to_tsvector("simple", chunk.content)` and `embedding_model`; set `status = "indexed"` if embeddings succeeded else `"indexed_fts"` (or `"parsed"` if 0 chunks).
     - `KnowledgeDocumentResponse`: include `collection_id: UUID | None = None`.
     - `GET /rag/documents`: support optional `collection_id: UUID | None = None` and `uncategorized: bool = False`.
     - `PATCH /rag/documents/{document_id}`: move document between collections or set to `None`.
     - `DELETE /rag/documents/{document_id}`: delete document.
   - `POST /rag/search`:
     - `RagSearchRequest`: add `collection_ids: list[UUID] = Field(default_factory=list)`.
     - `RagSearchHit`: add `collection_id: UUID | None = None`.
     - Call `hybrid_retrieve_chunks` with `resolve_embedding_config` fallback when `api_key_id` is omitted.
4. Add unit/integration tests in `backend/tests/test_rag_collections.py` covering collection CRUD, document upload/move/delete, 10MB limit, strict collection SQL pre-filtering, and FTS fallback without embeddings.
5. Run pytest + `ruff check app tests`. Commit cleanly.

---

## Task 3: Wire Live Scoped RAG into LangGraph Engine
**Files:**
- `backend/app/engine/nodes.py`
- `backend/app/api/v1/executions.py`
- `backend/app/rag/catalog.py` (include `rag_collection_ids` in `build_pool_node_summary` if present)
- `backend/tests/test_engine_rag.py` (new)

**Requirements:**
1. `backend/app/engine/nodes.py`:
   - Define `RagRetriever = Callable[[str, int, list[UUID]], Awaitable[list[RetrievedChunk]]]`.
   - Add `rag_retriever: RagRetriever | None = None` to `ExecutionRuntime`.
   - `build_agent_node`: when `node.data.rag_enabled` and `runtime.rag_retriever is not None`:
     - Query from `state.get("last_output", "")` (fallback `_extract_initial_prompt(state.get("input", {}))`).
     - Call `hits = await runtime.rag_retriever(query, node.data.rag_top_k, list(node.data.rag_collection_ids))`.
     - If non-empty, format bounded context block `[Source: {hit.filename} (chunk {hit.chunk_index})]\n{hit.content}` and append to system prompt.
     - Include `"rag_chunks_retrieved": len(hits)` in step metrics dict.
   - `build_tool_node`: when `node.data.tool_kind == "rag"` and `runtime.tool_executor is None` and `runtime.rag_retriever is not None`:
     - Query from `node.data.static_params.get("query") or state.get("last_output", "")`, `top_k = node.data.rag_top_k`, `collection_ids = list(node.data.rag_collection_ids)`.
     - Return `{"tool_kind": "rag", "chunks": [...], "output": formatted_text}`.
2. `backend/app/api/v1/executions.py`:
   - Add `_make_rag_retriever(db: AsyncSession, ctx: TenantContext) -> RagRetriever` calling `resolve_embedding_config(db, ctx)` and `hybrid_retrieve_chunks(...)`.
   - Pass `rag_retriever=_make_rag_retriever(db, ctx)` to all `ExecutionRuntime(...)` instantiations (`execute_workflow`, `stream_workflow_execution`, `resume_workflow_run`).
3. `backend/app/rag/catalog.py`: include `rag_collection_ids` in `build_pool_node_summary` if present in `cfg`.
4. Add `backend/tests/test_engine_rag.py` verifying:
   - `AgentNode(rag_enabled=True, rag_collection_ids=[col_a])` calls `rag_retriever` with `[col_a]` and injects sources into LLM system message.
   - `AgentNode(rag_enabled=False)` does NOT call `rag_retriever`.
   - `ToolNode(tool_kind="rag", rag_collection_ids=[col_a])` invokes `rag_retriever` and populates `last_output`.
5. Run pytest + `ruff check app tests`. Commit cleanly.

---

## Task 4: Frontend Schema, API Client & Knowledge Base Store
**Files:**
- `frontend/src/schemas/workflow.ts`
- `frontend/src/lib/api.ts`
- `frontend/src/stores/knowledgeStore.ts` (new)

**Requirements:**
1. `frontend/src/schemas/workflow.ts`:
   - `AgentNodeDataSchema`: add `rag_collection_ids: z.array(z.string().uuid()).default([])`.
   - `ToolNodeDataSchema`: add `rag_collection_ids: z.array(z.string().uuid()).default([])` and `rag_top_k: z.number().int().min(1).max(20).default(5)`.
2. `frontend/src/lib/api.ts`:
   - Add interfaces: `KnowledgeCollectionRecord`, `KnowledgeDocumentRecord`, `RagSearchHitRecord`.
   - Add API functions: `listKnowledgeCollections`, `createKnowledgeCollection`, `updateKnowledgeCollection`, `deleteKnowledgeCollection`, `listKnowledgeDocuments`, `uploadKnowledgeDocument` (supports `File` → base64 or text, `collection_id`), `updateKnowledgeDocument`, `deleteKnowledgeDocument`, `searchKnowledgeBase` (supports `collection_ids`, `top_k`).
3. Create `frontend/src/stores/knowledgeStore.ts`: Zustand store managing `collections`, `documents`, `loading`, `error`, and CRUD actions.
4. Run `npx tsc --noEmit` in `frontend/`. Commit cleanly.

---

## Task 5: Frontend UI (`/knowledge`, `TopNav`, `NodeInspector`, `PoolNodeModal`)
**Files:**
- `frontend/src/components/layout/TopNav.tsx`
- `frontend/src/app/knowledge/page.tsx` (new)
- `frontend/src/components/panels/NodeInspector.tsx`
- `frontend/src/components/panels/PoolNodeModal.tsx`

**Requirements:**
1. `TopNav.tsx`: add **Knowledge Base** link (`/knowledge`) next to `Visual Studio` and `Execution Runs` with active highlight.
2. `frontend/src/app/knowledge/page.tsx`: dark-mode Studio aesthetic (`slate-950`, `slate-900`, `sky-500/600`):
   - Left column: Collections ("All Documents", "Uncategorized", user collections with color dot, `document_count`, inline create/edit/delete).
   - Main area: Drag-and-drop / file picker upload zone (`.pdf`, `.txt`, `.md`, max 10 MB) + target collection selector; document list with collection dropdown (`PATCH`), chunk count, status badge (`indexed` emerald / `indexed_fts` sky / `parsed` amber), delete button.
   - Live RAG Search Tester panel: query input, multi-select collection filter, `top_k`, result cards (`filename · chunk # · score`, snippet).
3. `NodeInspector.tsx`: fetch collections when authenticated; show **Authorized Collections** checkboxes + helper text + `/knowledge` link under `Agent` when `rag_enabled`, and `rag_top_k` + **Authorized Collections** under `Tool` when `tool_kind === "rag"`.
4. `PoolNodeModal.tsx`: add `ragCollectionIds` state initialized from `poolNode.config.rag_collection_ids` and saved on submit for `agent` (when `ragEnabled`) and `tool` (when `toolKind === "rag"`).
5. Run `npx tsc --noEmit` and `npm run build` in `frontend/`. Commit cleanly.
