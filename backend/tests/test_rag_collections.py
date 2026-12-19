"""Unit tests for Knowledge Collections API, canonical schema, and hybrid scoped RAG retriever."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.api.v1 import rag as rag_api
from app.core.tenant import TenantContext
from app.db.models import KnowledgeCollection, KnowledgeDocument
from app.rag.retriever import RetrievedChunk, hybrid_retrieve_chunks, retrieve_similar_chunks
from app.schemas.workflow import WorkflowDefinition


def _compile_pg(stmt: Any) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


def _make_ctx() -> TenantContext:
    return TenantContext(tenant_id=uuid4(), workspace_id=uuid4(), user_id=uuid4(), role="owner")


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def scalars(self) -> _FakeResult:
        return _FakeResult([r[0] if isinstance(r, tuple) else r for r in self._rows])

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _RecordingSession:
    def __init__(
        self,
        *,
        execute_results: list[list[Any]] | None = None,
        scalar_results: list[Any] | None = None,
    ) -> None:
        self.executed_stmts: list[Any] = []
        self.scalar_stmts: list[Any] = []
        self.added: list[Any] = []
        self.deleted: list[Any] = []
        self.flushed = 0
        self._execute_results = list(execute_results or [])
        self._scalar_results = list(scalar_results or [])

    async def execute(self, stmt: Any) -> _FakeResult:
        self.executed_stmts.append(stmt)
        rows = self._execute_results.pop(0) if self._execute_results else []
        return _FakeResult(rows)

    async def scalar(self, stmt: Any) -> Any:
        self.scalar_stmts.append(stmt)
        return self._scalar_results.pop(0) if self._scalar_results else None

    async def scalars(self, stmt: Any) -> _FakeResult:
        self.executed_stmts.append(stmt)
        rows = self._execute_results.pop(0) if self._execute_results else []
        return _FakeResult(rows)

    def add(self, obj: Any) -> None:
        now = datetime.now(UTC)
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        if hasattr(obj, "created_at") and getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if hasattr(obj, "updated_at") and getattr(obj, "updated_at", None) is None:
            obj.updated_at = now
        self.added.append(obj)

    async def delete(self, obj: Any) -> None:
        self.deleted.append(obj)

    async def flush(self) -> None:
        self.flushed += 1


class _FakeEmbeddingClient:
    def __init__(
        self,
        *,
        vectors: list[list[float]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._vectors = vectors
        self._error = error

    async def aembed(
        self,
        texts: list[str],
        *,
        model: str = "text-embedding-3-small",
        api_key: str | None = None,
        dimensions: int | None = None,
    ) -> list[list[float]]:
        self.calls.append(
            {"texts": list(texts), "model": model, "api_key": api_key, "dimensions": dimensions}
        )
        if self._error is not None:
            raise self._error
        return self._vectors if self._vectors is not None else [[0.1] * 1536]


# ---------------------------------------------------------------------------
# 1. Canonical WorkflowDefinition schema
# ---------------------------------------------------------------------------


def test_workflow_definition_accepts_rag_collection_fields() -> None:
    col_a = uuid4()
    col_b = uuid4()
    wf = WorkflowDefinition.model_validate(
        {
            "nodes": [
                {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
                {
                    "id": "agent_1",
                    "type": "agent",
                    "position": {"x": 200, "y": 0},
                    "data": {
                        "label": "Legal Agent",
                        "rag_enabled": True,
                        "rag_top_k": 4,
                        "rag_collection_ids": [str(col_a)],
                    },
                },
                {
                    "id": "tool_1",
                    "type": "tool",
                    "position": {"x": 400, "y": 0},
                    "data": {
                        "label": "KB Search",
                        "tool_kind": "rag",
                        "rag_collection_ids": [str(col_a), str(col_b)],
                        "rag_top_k": 8,
                    },
                },
                {"id": "end", "type": "end", "position": {"x": 600, "y": 0}, "data": {"label": "End"}},
            ],
            "edges": [
                {"id": "e1", "source": "start", "target": "agent_1"},
                {"id": "e2", "source": "agent_1", "target": "tool_1"},
                {"id": "e3", "source": "tool_1", "target": "end"},
            ],
        }
    )
    assert wf.nodes[1].data.rag_collection_ids == [col_a]
    assert wf.nodes[2].data.rag_collection_ids == [col_a, col_b]
    assert wf.nodes[2].data.rag_top_k == 8


def test_workflow_definition_tool_rag_top_k_bounds() -> None:
    with pytest.raises(ValidationError):
        WorkflowDefinition.model_validate(
            {
                "nodes": [
                    {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
                    {
                        "id": "tool_1",
                        "type": "tool",
                        "position": {"x": 200, "y": 0},
                        "data": {"label": "KB Search", "tool_kind": "rag", "rag_top_k": 25},
                    },
                    {"id": "end", "type": "end", "position": {"x": 400, "y": 0}, "data": {"label": "End"}},
                ],
                "edges": [],
            }
        )


# ---------------------------------------------------------------------------
# 2. retrieve_similar_chunks SQL pre-filtering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retrieve_similar_chunks_filters_collection_and_model() -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    col_id = uuid4()
    doc_id = uuid4()
    row = SimpleNamespace(
        document_id=doc_id,
        filename="policy.pdf",
        collection_id=col_id,
        chunk_index=0,
        content="Refund policy within 30 days.",
        distance=0.15,
    )
    db = _RecordingSession(execute_results=[[row]])

    hits = await retrieve_similar_chunks(
        db,  # type: ignore[arg-type]
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        query_embedding=[0.2] * 1536,
        top_k=3,
        collection_ids=[col_id],
        embedding_model="text-embedding-3-small",
    )

    sql = _compile_pg(db.executed_stmts[0])
    assert "knowledge_documents.collection_id IN" in sql
    assert "document_chunks.embedding_model =" in sql
    assert "document_chunks.tenant_id =" in sql
    assert "document_chunks.workspace_id =" in sql
    assert len(hits) == 1
    assert hits[0].collection_id == col_id
    assert hits[0].score == pytest.approx(0.85)


@pytest.mark.asyncio
async def test_retrieve_similar_chunks_without_collection_ids() -> None:
    db = _RecordingSession(execute_results=[[]])

    await retrieve_similar_chunks(
        db,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        query_embedding=[0.1] * 1536,
        top_k=5,
        collection_ids=None,
    )
    sql = _compile_pg(db.executed_stmts[0])
    assert "knowledge_documents.collection_id IN" not in sql

    db2 = _RecordingSession(execute_results=[[]])
    await retrieve_similar_chunks(
        db2,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        query_embedding=[0.1] * 1536,
        top_k=5,
        collection_ids=[],
    )
    sql2 = _compile_pg(db2.executed_stmts[0])
    assert "knowledge_documents.collection_id IN" not in sql2


# ---------------------------------------------------------------------------
# 3. hybrid_retrieve_chunks (FTS, ILIKE fallback, DeepSeek-only, RRF)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hybrid_retrieve_empty_query_returns_empty() -> None:
    db = _RecordingSession()
    hits = await hybrid_retrieve_chunks(
        db,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        query="   ",
    )
    assert hits == []
    assert db.executed_stmts == []


@pytest.mark.asyncio
async def test_hybrid_retrieve_fts_and_ilike_collection_prefilter_deepseek_only() -> None:
    col_id = uuid4()
    doc_id = uuid4()
    chunk_id = uuid4()
    fts_row = SimpleNamespace(
        id=chunk_id,
        document_id=doc_id,
        filename="handbook.md",
        collection_id=col_id,
        chunk_index=0,
        content="Security incident escalation procedure",
        rank=0.8,
    )
    ilike_row = SimpleNamespace(
        id=uuid4(),
        document_id=doc_id,
        filename="handbook.md",
        collection_id=col_id,
        chunk_index=1,
        content="Always notify security team during incident",
    )
    db = _RecordingSession(execute_results=[[fts_row], [ilike_row]])

    hits = await hybrid_retrieve_chunks(
        db,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        query="security incident",
        top_k=3,
        collection_ids=[col_id],
        api_key=None,
        embedding_model=None,
    )

    assert len(db.executed_stmts) == 2
    fts_sql = _compile_pg(db.executed_stmts[0])
    ilike_sql = _compile_pg(db.executed_stmts[1])
    assert "knowledge_documents.collection_id IN" in fts_sql
    assert "plainto_tsquery" in fts_sql
    assert "knowledge_documents.collection_id IN" in ilike_sql
    assert "ILIKE" in ilike_sql.upper()
    assert "NOT IN" in ilike_sql.upper()
    assert len(hits) == 2
    assert all(h.collection_id == col_id for h in hits)


@pytest.mark.asyncio
async def test_hybrid_retrieve_embedding_failure_falls_back_to_fts() -> None:
    col_id = uuid4()
    fts_row = SimpleNamespace(
        id=uuid4(),
        document_id=uuid4(),
        filename="faq.txt",
        collection_id=col_id,
        chunk_index=0,
        content="Password reset instructions",
        rank=0.5,
    )
    db = _RecordingSession(execute_results=[[fts_row], []])
    failing_client = _FakeEmbeddingClient(error=RuntimeError("API quota exceeded"))

    hits = await hybrid_retrieve_chunks(
        db,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        query="password reset",
        top_k=2,
        collection_ids=[col_id],
        api_key="sk-test",
        embedding_model="text-embedding-3-small",
        embedding_client=failing_client,
    )

    assert len(failing_client.calls) == 1
    assert len(hits) == 1
    assert hits[0].filename == "faq.txt"


@pytest.mark.asyncio
async def test_hybrid_retrieve_combines_vector_and_fts_via_rrf() -> None:
    doc_shared = uuid4()
    doc_vec = uuid4()
    doc_fts = uuid4()
    col_id = uuid4()

    vec_rows = [
        SimpleNamespace(
            document_id=doc_vec,
            filename="vec.md",
            collection_id=col_id,
            chunk_index=0,
            content="vector only",
            distance=0.1,
        ),
        SimpleNamespace(
            document_id=doc_shared,
            filename="shared.md",
            collection_id=col_id,
            chunk_index=0,
            content="both vector and fts",
            distance=0.2,
        ),
    ]
    fts_rows = [
        SimpleNamespace(
            id=uuid4(),
            document_id=doc_shared,
            filename="shared.md",
            collection_id=col_id,
            chunk_index=0,
            content="both vector and fts",
            rank=0.9,
        ),
        SimpleNamespace(
            id=uuid4(),
            document_id=doc_fts,
            filename="fts.md",
            collection_id=col_id,
            chunk_index=0,
            content="fts only",
            rank=0.4,
        ),
    ]
    db = _RecordingSession(execute_results=[vec_rows, fts_rows, []])
    emb_client = _FakeEmbeddingClient(vectors=[[0.3] * 1536])

    hits = await hybrid_retrieve_chunks(
        db,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        query="both vector",
        top_k=3,
        collection_ids=[col_id],
        api_key="sk-test",
        embedding_model="text-embedding-3-small",
        embedding_client=emb_client,
    )

    assert len(hits) == 3
    # Shared document appears in both ranked lists -> highest RRF score.
    assert hits[0].document_id == doc_shared
    expected_shared = round(1.0 / (60 + 2) + 1.0 / (60 + 1), 6)
    assert hits[0].score == pytest.approx(expected_shared)


# ---------------------------------------------------------------------------
# 4. Collection CRUD & Document endpoints
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_collection_duplicate_returns_409() -> None:
    ctx = _make_ctx()
    existing = KnowledgeCollection(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="Finance",
        description=None,
        color="emerald",
    )
    db = _RecordingSession(scalar_results=[existing])

    with pytest.raises(HTTPException) as exc:
        await rag_api.create_collection(
            rag_api.KnowledgeCollectionCreateRequest(name="Finance"),
            ctx=ctx,
            db=db,  # type: ignore[arg-type]
        )
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_update_and_delete_missing_collection_return_404() -> None:
    ctx = _make_ctx()
    db = _RecordingSession(scalar_results=[None])
    with pytest.raises(HTTPException) as exc:
        await rag_api.update_collection(
            uuid4(),
            rag_api.KnowledgeCollectionUpdateRequest(name="Renamed"),
            ctx=ctx,
            db=db,  # type: ignore[arg-type]
        )
    assert exc.value.status_code == 404

    db2 = _RecordingSession(scalar_results=[None])
    with pytest.raises(HTTPException) as exc2:
        await rag_api.delete_collection(
            uuid4(),
            ctx=ctx,
            db=db2,  # type: ignore[arg-type]
        )
    assert exc2.value.status_code == 404


@pytest.mark.asyncio
async def test_list_collections_returns_grouped_document_counts() -> None:
    ctx = _make_ctx()
    now = datetime.now(UTC)
    col = KnowledgeCollection(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="HR",
        description="HR docs",
        color="violet",
        created_at=now,
        updated_at=now,
    )
    db = _RecordingSession(execute_results=[[(col, 3)]])

    items = await rag_api.list_collections(ctx=ctx, db=db)  # type: ignore[arg-type]
    assert len(items) == 1
    assert items[0].name == "HR"
    assert items[0].document_count == 3
    sql = _compile_pg(db.executed_stmts[0])
    assert "LEFT OUTER JOIN knowledge_documents" in sql
    assert "GROUP BY knowledge_collections.id" in sql


@pytest.mark.asyncio
async def test_delete_collection_returns_204() -> None:
    ctx = _make_ctx()
    col = KnowledgeCollection(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="Temp",
        color="sky",
    )
    db = _RecordingSession(scalar_results=[col])

    resp = await rag_api.delete_collection(col.id, ctx=ctx, db=db)  # type: ignore[arg-type]
    assert resp.status_code == 204
    assert db.deleted == [col]


@pytest.mark.asyncio
async def test_ingest_document_rejects_oversized_payload_with_413() -> None:
    ctx = _make_ctx()
    oversized = b"a" * (rag_api.MAX_DOCUMENT_BYTES + 1)
    payload = rag_api.DocumentIngestRequest(
        filename="big.txt",
        content_type="text/plain",
        content_base64=base64.b64encode(oversized).decode("ascii"),
    )
    db = _RecordingSession()

    with pytest.raises(HTTPException) as exc:
        await rag_api.ingest_document(payload, ctx=ctx, db=db)  # type: ignore[arg-type]
    assert exc.value.status_code == 413


@pytest.mark.asyncio
async def test_ingest_document_rejects_invalid_base64_with_422() -> None:
    ctx = _make_ctx()
    payload = rag_api.DocumentIngestRequest(
        filename="bad.txt",
        content_type="text/plain",
        content_base64="!!!not-base64!!!",
    )
    db = _RecordingSession()

    with pytest.raises(HTTPException) as exc:
        await rag_api.ingest_document(payload, ctx=ctx, db=db)  # type: ignore[arg-type]
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_ingest_document_fts_only_without_embedding_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()

    async def _no_emb(db: Any, ctx: Any) -> None:
        return None

    monkeypatch.setattr(rag_api, "resolve_embedding_config", _no_emb)
    db = _RecordingSession()

    resp = await rag_api.ingest_document(
        rag_api.DocumentIngestRequest(
            filename="notes.txt",
            content_text="Quarterly roadmap and milestones for platform.",
        ),
        ctx=ctx,
        db=db,  # type: ignore[arg-type]
    )
    assert resp.status == "indexed_fts"
    assert resp.chunk_count >= 1
    assert resp.collection_id is None


@pytest.mark.asyncio
async def test_list_documents_filters_by_collection_and_uncategorized() -> None:
    ctx = _make_ctx()
    col_id = uuid4()
    db = _RecordingSession(execute_results=[[], []])

    await rag_api.list_documents(collection_id=col_id, uncategorized=False, ctx=ctx, db=db)  # type: ignore[arg-type]
    await rag_api.list_documents(collection_id=col_id, uncategorized=True, ctx=ctx, db=db)  # type: ignore[arg-type]

    sql_by_col = _compile_pg(db.executed_stmts[0])
    sql_uncat = _compile_pg(db.executed_stmts[1])
    assert "knowledge_documents.collection_id =" in sql_by_col
    assert "knowledge_documents.collection_id IS NULL" in sql_uncat


@pytest.mark.asyncio
async def test_update_document_moves_collection_and_validates_workspace() -> None:
    ctx = _make_ctx()
    now = datetime.now(UTC)
    doc = KnowledgeDocument(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        collection_id=None,
        filename="guide.md",
        content_type="text/markdown",
        status="indexed_fts",
        chunk_count=2,
        created_at=now,
    )
    target_col = KnowledgeCollection(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="Engineering",
        color="sky",
    )
    db = _RecordingSession(scalar_results=[doc, target_col])

    resp = await rag_api.update_document(
        doc.id,
        rag_api.DocumentUpdateRequest(collection_id=target_col.id),
        ctx=ctx,
        db=db,  # type: ignore[arg-type]
    )
    assert resp.collection_id == target_col.id

    db_missing_col = _RecordingSession(scalar_results=[doc, None])
    with pytest.raises(HTTPException) as exc:
        await rag_api.update_document(
            doc.id,
            rag_api.DocumentUpdateRequest(collection_id=uuid4()),
            ctx=ctx,
            db=db_missing_col,  # type: ignore[arg-type]
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_delete_document_returns_204_and_404_when_missing() -> None:
    ctx = _make_ctx()
    doc = KnowledgeDocument(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        filename="old.txt",
        content_type="text/plain",
        status="parsed",
        chunk_count=0,
    )
    db = _RecordingSession(scalar_results=[doc])
    resp = await rag_api.delete_document(doc.id, ctx=ctx, db=db)  # type: ignore[arg-type]
    assert resp.status_code == 204
    assert db.deleted == [doc]

    db_missing = _RecordingSession(scalar_results=[None])
    with pytest.raises(HTTPException) as exc:
        await rag_api.delete_document(uuid4(), ctx=ctx, db=db_missing)  # type: ignore[arg-type]
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_search_endpoint_forwards_collection_ids_and_returns_collection_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    col_id = uuid4()
    doc_id = uuid4()
    captured: dict[str, Any] = {}

    async def _no_emb(db: Any, ctx: Any) -> None:
        return None

    async def _fake_hybrid(db: Any, **kwargs: Any) -> list[RetrievedChunk]:
        captured.update(kwargs)
        return [
            RetrievedChunk(
                document_id=doc_id,
                filename="contract.pdf",
                chunk_index=0,
                content="Clause 4.1",
                score=0.92,
                collection_id=col_id,
            )
        ]

    monkeypatch.setattr(rag_api, "resolve_embedding_config", _no_emb)
    monkeypatch.setattr(rag_api, "hybrid_retrieve_chunks", _fake_hybrid)

    db = _RecordingSession()
    hits = await rag_api.search_knowledge_base(
        rag_api.RagSearchRequest(query="termination clause", top_k=3, collection_ids=[col_id]),
        ctx=ctx,
        db=db,  # type: ignore[arg-type]
    )

    assert captured["collection_ids"] == [col_id]
    assert captured["top_k"] == 3
    assert len(hits) == 1
    assert hits[0].collection_id == col_id
