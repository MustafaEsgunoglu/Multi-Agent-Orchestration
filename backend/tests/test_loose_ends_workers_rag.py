"""Tests for Task 5: RAG retriever batching/determinism and Celery worker parity."""

from __future__ import annotations

import logging
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.pool import NullPool

from app.db.models import DocumentChunk, ExecutionRun, KnowledgeDocument, Workflow
from app.rag.retriever import LiteLLMEmbeddingClient, hybrid_retrieve_chunks
from app.workers import tasks as worker_tasks


class _FakeBeginCtx:
    def __init__(self, session: _FakeSession) -> None:
        self._session = session

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            self._session.committed = True
        else:
            self._session.rolled_back = True
        return False


class _FakeSession:
    def __init__(self, scalar_results: list[object] | None = None) -> None:
        self._scalar_results = list(scalar_results or [])
        self.added: list[object] = []
        self.committed = False
        self.rolled_back = False

    def begin(self) -> _FakeBeginCtx:
        return _FakeBeginCtx(self)

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def scalar(self, stmt):
        if self._scalar_results:
            return self._scalar_results.pop(0)
        return None

    async def execute(self, stmt):
        return SimpleNamespace(all=list, scalars=lambda: SimpleNamespace(all=list))

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False


class _FakeEngine:
    def __init__(self) -> None:
        self.disposed = False

    async def dispose(self) -> None:
        self.disposed = True


def _make_session_factory(sessions: list[_FakeSession]):
    idx = 0

    def _factory() -> _FakeSession:
        nonlocal idx
        session = sessions[idx]
        idx += 1
        return session

    return _factory


@pytest.mark.asyncio
async def test_litellm_embedding_client_batches_64_and_preserves_order(monkeypatch) -> None:
    calls: list[list[str]] = []

    async def fake_aembedding(**kwargs):
        batch = list(kwargs["input"])
        calls.append(batch)
        return SimpleNamespace(
            data=[{"embedding": [float(int(text.split("_")[1]))]} for text in batch]
        )

    fake_litellm = types.ModuleType("litellm")
    fake_litellm.aembedding = fake_aembedding
    monkeypatch.setitem(sys.modules, "litellm", fake_litellm)

    texts = [f"chunk_{i}" for i in range(130)]
    client = LiteLLMEmbeddingClient()
    vectors = await client.aembed(texts, model="text-embedding-3-small", api_key="sk-test")

    assert [len(b) for b in calls] == [64, 64, 2]
    assert vectors == [[float(i)] for i in range(130)]


@pytest.mark.asyncio
async def test_litellm_embedding_client_empty_input_returns_empty(monkeypatch) -> None:
    called = False

    async def fake_aembedding(**kwargs):
        nonlocal called
        called = True
        return SimpleNamespace(data=[])

    fake_litellm = types.ModuleType("litellm")
    fake_litellm.aembedding = fake_aembedding
    monkeypatch.setitem(sys.modules, "litellm", fake_litellm)

    vectors = await LiteLLMEmbeddingClient().aembed([], model="text-embedding-3-small")
    assert vectors == []
    assert not called


@pytest.mark.asyncio
async def test_hybrid_retrieve_chunks_orders_ilike_fallback_deterministically() -> None:
    executed_stmts: list[object] = []

    class _RecordingDB:
        async def execute(self, stmt):
            executed_stmts.append(stmt)
            return SimpleNamespace(all=list)

    hits = await hybrid_retrieve_chunks(
        _RecordingDB(),  # type: ignore[arg-type]
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        query="refund policy",
        top_k=5,
    )
    assert hits == []
    assert len(executed_stmts) == 2
    ilike_sql = str(executed_stmts[1])
    assert "ORDER BY document_chunks.created_at DESC" in ilike_sql


def test_create_worker_session_factory_uses_null_pool(monkeypatch) -> None:
    captured_kwargs: dict[str, object] = {}
    fake_engine = object()

    def fake_create_async_engine(url: str, **kwargs):
        captured_kwargs["url"] = url
        captured_kwargs.update(kwargs)
        return fake_engine

    monkeypatch.setattr(worker_tasks, "create_async_engine", fake_create_async_engine)
    monkeypatch.setattr(worker_tasks, "async_sessionmaker", lambda eng, **kw: (eng, kw))

    engine, factory = worker_tasks._create_worker_session_factory()
    assert engine is fake_engine
    assert captured_kwargs["poolclass"] is NullPool
    assert captured_kwargs["future"] is True
    assert factory == (fake_engine, {"expire_on_commit": False})


@pytest.mark.asyncio
async def test_ingest_document_async_populates_model_and_search_vector_with_gemini_dims(
    monkeypatch,
) -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    doc_id = uuid4()
    doc = KnowledgeDocument(
        id=doc_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        filename="notes.txt",
        content_type="text/plain",
        status="pending",
        chunk_count=0,
        metadata_json={},
    )
    session = _FakeSession(scalar_results=[doc])
    engine = _FakeEngine()

    monkeypatch.setattr(
        worker_tasks,
        "_create_worker_session_factory",
        lambda: (engine, _make_session_factory([session])),
    )
    monkeypatch.setattr(worker_tasks, "set_tenant_context", AsyncMock())
    monkeypatch.setattr(
        worker_tasks,
        "resolve_embedding_config",
        AsyncMock(return_value=("gemini/gemini-embedding-001", "AIzaFakeKeyValue1234", 1536)),
    )

    embed_calls: list[dict[str, object]] = []

    async def fake_aembed(self, texts, *, model="text-embedding-3-small", api_key=None, dimensions=None):
        embed_calls.append({"texts": texts, "model": model, "api_key": api_key, "dimensions": dimensions})
        return [[0.1] * 4 for _ in texts]

    monkeypatch.setattr(worker_tasks.LiteLLMEmbeddingClient, "aembed", fake_aembed)

    result = await worker_tasks._ingest_document_async(
        document_id=doc_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        raw_bytes=b"Hello world knowledge document content.",
        filename="notes.txt",
        content_type="text/plain",
    )

    assert result["status"] == "indexed"
    assert doc.status == "indexed"
    assert session.committed is True
    assert engine.disposed is True
    assert len(embed_calls) == 1
    assert embed_calls[0]["dimensions"] == 1536
    assert embed_calls[0]["model"] == "gemini/gemini-embedding-001"

    chunks = [obj for obj in session.added if isinstance(obj, DocumentChunk)]
    assert len(chunks) == 1
    assert chunks[0].embedding_model == "gemini/gemini-embedding-001"
    assert chunks[0].search_vector is not None


@pytest.mark.asyncio
async def test_ingest_document_async_falls_back_to_indexed_fts_and_logs_only_exc_type(
    monkeypatch, caplog
) -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    doc_id = uuid4()
    doc = KnowledgeDocument(
        id=doc_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        filename="notes.txt",
        content_type="text/plain",
        status="pending",
        chunk_count=0,
        metadata_json={},
    )
    session = _FakeSession(scalar_results=[doc])
    engine = _FakeEngine()

    monkeypatch.setattr(
        worker_tasks,
        "_create_worker_session_factory",
        lambda: (engine, _make_session_factory([session])),
    )
    monkeypatch.setattr(worker_tasks, "set_tenant_context", AsyncMock())
    monkeypatch.setattr(
        worker_tasks,
        "resolve_embedding_config",
        AsyncMock(return_value=("text-embedding-3-small", "sk-secret-raw-token", None)),
    )

    async def failing_aembed(self, texts, **kwargs):
        raise RuntimeError("Upstream failed with sk-secret-raw-token")

    monkeypatch.setattr(worker_tasks.LiteLLMEmbeddingClient, "aembed", failing_aembed)

    with caplog.at_level(logging.WARNING):
        result = await worker_tasks._ingest_document_async(
            document_id=doc_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            raw_bytes=b"Fallback FTS document body.",
            filename="notes.txt",
            content_type="text/plain",
        )

    assert result["status"] == "indexed_fts"
    assert doc.status == "indexed_fts"
    assert session.committed is True
    assert engine.disposed is True
    assert "RuntimeError" in caplog.text
    assert "sk-secret-raw-token" not in caplog.text
    assert "Upstream failed" not in caplog.text

    chunks = [obj for obj in session.added if isinstance(obj, DocumentChunk)]
    assert len(chunks) == 1
    assert chunks[0].embedding is None
    assert chunks[0].embedding_model is None
    assert chunks[0].search_vector is not None


@pytest.mark.asyncio
async def test_ingest_document_async_marks_failed_on_fatal_error_and_disposes(
    monkeypatch,
) -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    doc_id = uuid4()
    doc = KnowledgeDocument(
        id=doc_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        filename="bad.pdf",
        content_type="application/pdf",
        status="pending",
        chunk_count=0,
        metadata_json={},
    )
    err_session = _FakeSession(scalar_results=[doc])
    engine = _FakeEngine()

    monkeypatch.setattr(
        worker_tasks,
        "_create_worker_session_factory",
        lambda: (engine, _make_session_factory([err_session])),
    )
    monkeypatch.setattr(worker_tasks, "set_tenant_context", AsyncMock())
    monkeypatch.setattr(
        worker_tasks,
        "parse_document_bytes",
        MagicMock(side_effect=ValueError("corrupt pdf")),
    )

    with pytest.raises(ValueError, match="corrupt pdf"):
        await worker_tasks._ingest_document_async(
            document_id=doc_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            raw_bytes=b"not-a-pdf",
            filename="bad.pdf",
            content_type="application/pdf",
        )

    assert doc.status == "failed"
    assert err_session.committed is True
    assert engine.disposed is True


@pytest.mark.asyncio
async def test_execute_workflow_bg_resolves_pool_nodes_uses_checkpointer_and_disposes(
    monkeypatch,
) -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    workflow_id = uuid4()
    run_id = uuid4()
    workflow = Workflow(
        id=workflow_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        name="WF",
        definition={"nodes": [], "edges": []},
    )
    run = ExecutionRun(
        id=run_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        workflow_id=workflow_id,
        status="running",
        input_payload={},
    )
    session = _FakeSession(scalar_results=[workflow, run])
    engine = _FakeEngine()
    fake_cp = object()
    resolved_def = {"nodes": [{"id": "n1"}], "edges": []}

    pool_mock = AsyncMock(return_value=resolved_def)
    compile_calls: list[dict[str, object]] = []

    class _FakeCompiled:
        async def ainvoke(self, payload, thread_id=None):
            return SimpleNamespace(
                status="completed",
                output={"ok": True},
                total_tokens=42,
                total_cost_usd=0.001,
                step_metrics=[],
            )

    def fake_compile_workflow(defn, runtime, *, checkpointer=None):
        compile_calls.append({"definition": defn, "runtime": runtime, "checkpointer": checkpointer})
        return _FakeCompiled()

    monkeypatch.setattr(
        worker_tasks,
        "_create_worker_session_factory",
        lambda: (engine, _make_session_factory([session])),
    )
    monkeypatch.setattr(worker_tasks, "set_tenant_context", AsyncMock())
    monkeypatch.setattr(worker_tasks, "resolve_workflow_pool_nodes", pool_mock)
    monkeypatch.setattr(worker_tasks, "get_checkpointer", lambda: fake_cp)
    monkeypatch.setattr(worker_tasks, "compile_workflow", fake_compile_workflow)

    res = await worker_tasks._execute_workflow_bg(
        run_id=run_id,
        workflow_id=workflow_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        input_payload={"prompt": "hi"},
    )

    assert res == {"run_id": str(run_id), "status": "completed"}
    assert run.status == "completed"
    assert run.completed_at is not None
    assert session.committed is True
    assert engine.disposed is True
    pool_mock.assert_awaited_once()
    assert len(compile_calls) == 1
    assert compile_calls[0]["definition"] == resolved_def
    assert compile_calls[0]["checkpointer"] is fake_cp


@pytest.mark.asyncio
async def test_execute_workflow_bg_raises_on_missing_api_key_and_commits_sanitized_failure(
    monkeypatch,
) -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    workflow_id = uuid4()
    run_id = uuid4()
    missing_key_id = uuid4()
    workflow = Workflow(
        id=workflow_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        name="WF",
        definition={"nodes": [], "edges": []},
    )
    run = ExecutionRun(
        id=run_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        workflow_id=workflow_id,
        status="running",
        input_payload={},
    )
    # 1st session: workflow, run, missing api_key -> None
    main_session = _FakeSession(scalar_results=[workflow, run, None])
    # 2nd session: err_db reloads run and marks failed
    err_session = _FakeSession(scalar_results=[run])
    engine = _FakeEngine()

    class _FakeCompiled:
        def __init__(self, runtime) -> None:
            self._runtime = runtime

        async def ainvoke(self, payload, thread_id=None):
            await self._runtime.api_key_resolver(missing_key_id)
            raise AssertionError("Should have raised for missing api_key_id")

    monkeypatch.setattr(
        worker_tasks,
        "_create_worker_session_factory",
        lambda: (engine, _make_session_factory([main_session, err_session])),
    )
    monkeypatch.setattr(worker_tasks, "set_tenant_context", AsyncMock())
    monkeypatch.setattr(
        worker_tasks,
        "resolve_workflow_pool_nodes",
        AsyncMock(return_value=workflow.definition),
    )
    monkeypatch.setattr(
        worker_tasks,
        "compile_workflow",
        lambda defn, runtime, **kw: _FakeCompiled(runtime),
    )

    with pytest.raises(ValueError, match=str(missing_key_id)):
        await worker_tasks._execute_workflow_bg(
            run_id=run_id,
            workflow_id=workflow_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            input_payload={"prompt": "hi"},
        )

    assert run.status == "failed"
    assert run.completed_at is not None
    assert "ValueError" in (run.error_message or "")
    assert err_session.committed is True
    assert main_session.rolled_back is True
    assert engine.disposed is True


@pytest.mark.asyncio
async def test_execute_workflow_bg_sanitizes_secret_in_failed_run_error(
    monkeypatch,
) -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    workflow_id = uuid4()
    run_id = uuid4()
    workflow = Workflow(
        id=workflow_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        name="WF",
        definition={"nodes": [], "edges": []},
    )
    run = ExecutionRun(
        id=run_id,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        workflow_id=workflow_id,
        status="running",
        input_payload={},
    )
    main_session = _FakeSession(scalar_results=[workflow, run])
    err_session = _FakeSession(scalar_results=[run])
    engine = _FakeEngine()

    class _FailingCompiled:
        async def ainvoke(self, payload, thread_id=None):
            raise RuntimeError("Bad auth header Bearer abcdefgh12345678 and sk-secretkey999999")

    monkeypatch.setattr(
        worker_tasks,
        "_create_worker_session_factory",
        lambda: (engine, _make_session_factory([main_session, err_session])),
    )
    monkeypatch.setattr(worker_tasks, "set_tenant_context", AsyncMock())
    monkeypatch.setattr(
        worker_tasks,
        "resolve_workflow_pool_nodes",
        AsyncMock(return_value=workflow.definition),
    )
    monkeypatch.setattr(
        worker_tasks,
        "compile_workflow",
        lambda defn, runtime, **kw: _FailingCompiled(),
    )

    with pytest.raises(RuntimeError):
        await worker_tasks._execute_workflow_bg(
            run_id=run_id,
            workflow_id=workflow_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            input_payload={},
        )

    assert run.status == "failed"
    assert run.completed_at is not None
    assert "abcdefgh12345678" not in (run.error_message or "")
    assert "sk-secretkey999999" not in (run.error_message or "")
    assert "[REDACTED]" in (run.error_message or "")
    assert err_session.committed is True
    assert engine.disposed is True
