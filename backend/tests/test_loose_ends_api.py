"""Tests for Task 2: checkpointer, execution persistence, auth, SSRF, and PATCH semantics."""

from __future__ import annotations

import base64
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import MemorySaver

os.environ.setdefault("MASTER_ENCRYPTION_KEY", "01" * 32)

from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import ExecutionRun, KnowledgeDocument, McpServer, NodePool, RunStep, Workflow
from app.db.rls import get_tenant_db
from app.engine import checkpointer as checkpointer_mod
from app.engine.compiler import ExecutionResult
from app.main import app


def _make_ctx() -> TenantContext:
    return TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )


def _simple_workflow(ctx: TenantContext) -> Workflow:
    return Workflow(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="Test WF",
        description="Initial description",
        definition={
            "schema_version": "1.0",
            "nodes": [
                {
                    "id": "start-1",
                    "type": "start",
                    "position": {"x": 0, "y": 0},
                    "data": {"label": "Start"},
                },
                {
                    "id": "end-1",
                    "type": "end",
                    "position": {"x": 200, "y": 0},
                    "data": {"label": "End"},
                },
            ],
            "edges": [{"id": "e1", "source": "start-1", "target": "end-1"}],
        },
        version=1,
        is_active=True,
    )


class _FakeDb:
    def __init__(self, *, scalar_values: list[Any] | None = None) -> None:
        self._scalar_values = list(scalar_values or [])
        self.added: list[Any] = []
        self.flushed = 0
        self.committed = 0

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        if hasattr(obj, "created_at") and getattr(obj, "created_at", None) is None:
            obj.created_at = datetime.now(UTC)
        if hasattr(obj, "updated_at") and getattr(obj, "updated_at", None) is None:
            obj.updated_at = datetime.now(UTC)
        self.added.append(obj)

    async def scalar(self, _stmt: Any) -> Any:
        if self._scalar_values:
            return self._scalar_values.pop(0)
        return None

    async def scalars(self, _stmt: Any) -> Any:
        result = MagicMock()
        result.all.return_value = []
        return result

    async def execute(self, _stmt: Any) -> Any:
        result = MagicMock()
        result.all.return_value = []
        return result

    async def flush(self) -> None:
        self.flushed += 1

    async def commit(self) -> None:
        self.committed += 1


def _fake_session_factory(persist_db: _FakeDb):
    @asynccontextmanager
    async def _begin():
        yield

    class _Ctx:
        async def __aenter__(self):
            return persist_db

        async def __aexit__(self, exc_type, exc, tb):
            return False

    persist_db.begin = _begin  # type: ignore[attr-defined]
    return lambda: _Ctx()


@pytest.fixture(autouse=True)
def _cleanup_overrides():
    yield
    app.dependency_overrides.clear()
    checkpointer_mod.set_checkpointer_for_tests(None)


@pytest.mark.asyncio
async def test_parse_execution_attachment_requires_auth() -> None:
    payload = {
        "filename": "notes.txt",
        "content_type": "text/plain",
        "content_base64": base64.b64encode(b"hello world").decode("ascii"),
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/api/v1/executions/attachments/parse", json=payload)

    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_checkpointer_test_mode_and_override() -> None:
    cp = await checkpointer_mod.init_checkpointer(
        "postgresql+asyncpg://user:pass@localhost:5432/db",
        app_env="test",
    )
    assert isinstance(cp, MemorySaver)
    assert checkpointer_mod.get_checkpointer() is cp

    override = MemorySaver()
    checkpointer_mod.set_checkpointer_for_tests(override)
    assert checkpointer_mod.get_checkpointer() is override

    await checkpointer_mod.close_checkpointer()
    assert isinstance(checkpointer_mod.get_checkpointer(), MemorySaver)


@pytest.mark.asyncio
async def test_execute_workflow_failure_commits_sanitized_error() -> None:
    ctx = _make_ctx()
    wf = _simple_workflow(ctx)
    db = _FakeDb(scalar_values=[wf])
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: db

    fake_compiled = MagicMock()
    fake_compiled.ainvoke = AsyncMock(
        side_effect=RuntimeError("Upstream failed with sk-secretkey1234567890")
    )

    with (
        patch(
            "app.api.v1.executions.resolve_workflow_pool_nodes",
            new=AsyncMock(return_value=wf.definition),
        ),
        patch("app.api.v1.executions.compile_workflow", return_value=fake_compiled),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                f"/api/v1/workflows/{wf.id}/execute",
                json={"input": {"prompt": "hi"}},
            )

    assert resp.status_code == 500
    assert "sk-secretkey1234567890" not in resp.text
    assert db.committed == 1
    runs = [obj for obj in db.added if isinstance(obj, ExecutionRun)]
    assert len(runs) == 1
    run = runs[0]
    assert run.status == "failed"
    assert run.completed_at is not None
    assert run.error_message is not None
    assert "sk-secretkey1234567890" not in run.error_message
    assert "[REDACTED]" in run.error_message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("events", "expected_status", "expected_steps"),
    [
        (
            [
                {"event": "run_started", "data": {"thread_id": "t"}},
                {
                    "event": "node_completed",
                    "data": {
                        "thread_id": "t",
                        "node_id": "agent-1",
                        "metric": {
                            "node_id": "agent-1",
                            "node_type": "agent",
                            "status": "completed",
                            "prompt_tokens": 10,
                            "completion_tokens": 5,
                            "estimated_cost_usd": 0.001,
                            "latency_ms": 42,
                        },
                        "total_tokens": 15,
                        "total_cost_usd": 0.001,
                    },
                },
                {
                    "event": "run_completed",
                    "data": {
                        "thread_id": "t",
                        "output": {"result": "done"},
                        "total_tokens": 15,
                        "total_cost_usd": 0.001,
                    },
                },
            ],
            "completed",
            1,
        ),
        (
            [
                {"event": "run_started", "data": {"thread_id": "t"}},
                {
                    "event": "node_completed",
                    "data": {
                        "thread_id": "t",
                        "node_id": "agent-1",
                        "metric": {
                            "node_id": "agent-1",
                            "node_type": "agent",
                            "status": "completed",
                            "prompt_tokens": 4,
                            "completion_tokens": 2,
                            "estimated_cost_usd": 0.0,
                        },
                    },
                },
                {
                    "event": "human_approval_required",
                    "data": {"thread_id": "t", "interrupt": {"prompt": "Approve?"}},
                },
            ],
            "waiting_for_approval",
            1,
        ),
        (
            [
                {"event": "run_started", "data": {"thread_id": "t"}},
                {
                    "event": "run_failed",
                    "data": {"thread_id": "t", "error": "Boom Bearer supersecret12345"},
                },
            ],
            "failed",
            0,
        ),
    ],
)
async def test_stream_workflow_execution_persists_steps_and_final_status(
    events: list[dict[str, Any]],
    expected_status: str,
    expected_steps: int,
) -> None:
    ctx = _make_ctx()
    wf = _simple_workflow(ctx)
    req_db = _FakeDb(scalar_values=[wf])
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: req_db

    persisted_run = ExecutionRun(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        workflow_id=wf.id,
        status="running",
        input_payload={},
        started_at=datetime.now(UTC),
    )
    persist_db = _FakeDb(scalar_values=[persisted_run])

    async def _fake_stream(_input, *, thread_id):
        for evt in events:
            yield evt

    fake_compiled = MagicMock()
    fake_compiled.astream_events = _fake_stream

    with (
        patch(
            "app.api.v1.executions.resolve_workflow_pool_nodes",
            new=AsyncMock(return_value=wf.definition),
        ),
        patch("app.api.v1.executions.compile_workflow", return_value=fake_compiled),
        patch(
            "app.api.v1.executions.get_session_factory",
            return_value=_fake_session_factory(persist_db),
        ),
        patch("app.api.v1.executions.set_tenant_context", new=AsyncMock()),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                f"/api/v1/workflows/{wf.id}/stream",
                json={"input": {"prompt": "hi"}},
            )

    assert resp.status_code == 200
    assert req_db.committed == 1
    assert persisted_run.status == expected_status
    steps = [obj for obj in persist_db.added if isinstance(obj, RunStep)]
    assert len(steps) == expected_steps
    if expected_status == "failed":
        assert persisted_run.error_message is not None
        assert "supersecret12345" not in persisted_run.error_message
        assert "[REDACTED]" in persisted_run.error_message
        assert "supersecret12345" not in resp.text


@pytest.mark.asyncio
async def test_resume_skips_existing_steps_and_commits_on_error() -> None:
    ctx = _make_ctx()
    wf = _simple_workflow(ctx)
    run = ExecutionRun(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        workflow_id=wf.id,
        status="waiting_for_approval",
        input_payload={},
        started_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        total_tokens=0,
        estimated_cost_usd=Decimal("0"),
    )
    # 1 existing step already persisted before resume
    db = _FakeDb(scalar_values=[run, wf, 1])
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: db

    fake_result = ExecutionResult(
        status="completed",
        thread_id=str(run.id),
        output={"result": "approved"},
        interrupt_payload=None,
        total_tokens=20,
        total_cost_usd=0.002,
        step_metrics=[
            {"node_id": "step-1", "node_type": "agent", "status": "completed"},
            {"node_id": "step-2", "node_type": "human_approval", "status": "completed"},
        ],
    )
    fake_compiled = MagicMock()
    fake_compiled.aresume = AsyncMock(return_value=fake_result)

    with (
        patch(
            "app.api.v1.executions.resolve_workflow_pool_nodes",
            new=AsyncMock(return_value=wf.definition),
        ),
        patch("app.api.v1.executions.compile_workflow", return_value=fake_compiled),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                f"/api/v1/runs/{run.id}/resume",
                json={"action": "approve"},
            )

    assert resp.status_code == 200
    added_steps = [obj for obj in db.added if isinstance(obj, RunStep)]
    assert len(added_steps) == 1
    assert added_steps[0].node_id == "step-2"

    # Now verify error path commits failed status
    run_err = ExecutionRun(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        workflow_id=wf.id,
        status="waiting_for_approval",
        input_payload={},
        started_at=datetime.now(UTC),
    )
    db_err = _FakeDb(scalar_values=[run_err, wf])
    app.dependency_overrides[get_tenant_db] = lambda: db_err
    fake_compiled.aresume = AsyncMock(side_effect=RuntimeError("boom sk-1234567890abcdef"))

    with (
        patch(
            "app.api.v1.executions.resolve_workflow_pool_nodes",
            new=AsyncMock(return_value=wf.definition),
        ),
        patch("app.api.v1.executions.compile_workflow", return_value=fake_compiled),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp_err = await client.post(
                f"/api/v1/runs/{run_err.id}/resume",
                json={"action": "approve"},
            )

    assert resp_err.status_code == 500
    assert db_err.committed == 1
    assert run_err.status == "failed"
    assert run_err.completed_at is not None
    assert "sk-1234567890abcdef" not in (run_err.error_message or "")


@pytest.mark.asyncio
async def test_mcp_rejects_ssrf_and_invalid_sse_url_on_register_and_update() -> None:
    ctx = _make_ctx()
    server = McpServer(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="Remote SSE",
        transport="sse",
        endpoint_or_command="https://mcp.example.com/sse",
        is_active=True,
        created_at=datetime.now(UTC),
    )
    db = _FakeDb(scalar_values=[server])
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: db

    with patch(
        "app.engine.mcp_client.get_settings",
        return_value=SimpleNamespace(app_env="production"),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            reg_resp = await client.post(
                "/api/v1/integrations/mcp-servers",
                json={
                    "name": "Bad SSE",
                    "transport": "sse",
                    "endpoint_or_command": "http://169.254.169.254/latest/meta-data",
                },
            )
            upd_resp = await client.patch(
                f"/api/v1/integrations/mcp-servers/{server.id}",
                json={"endpoint_or_command": "http://127.0.0.1:8080/sse"},
            )

    assert reg_resp.status_code == 400
    assert upd_resp.status_code == 400


@pytest.mark.asyncio
async def test_rag_parse_failure_returns_400_and_patch_preserves_collection_id() -> None:
    ctx = _make_ctx()
    db = _FakeDb()
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: db

    with patch(
        "app.api.v1.rag.parse_document_bytes",
        side_effect=ValueError("corrupt pdf"),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/v1/rag/documents",
                json={
                    "filename": "broken.pdf",
                    "content_type": "application/pdf",
                    "content_base64": base64.b64encode(b"not-a-pdf").decode("ascii"),
                },
            )

    assert resp.status_code == 400
    assert "ValueError" in resp.json()["detail"]

    col_id = uuid4()
    doc = KnowledgeDocument(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        collection_id=col_id,
        filename="keep.txt",
        content_type="text/plain",
        status="indexed_fts",
        chunk_count=1,
        created_at=datetime.now(UTC),
    )
    db_patch = _FakeDb(scalar_values=[doc])
    app.dependency_overrides[get_tenant_db] = lambda: db_patch

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        patch_resp = await client.patch(f"/api/v1/rag/documents/{doc.id}", json={})

    assert patch_resp.status_code == 200
    assert doc.collection_id == col_id
    assert UUID(patch_resp.json()["collection_id"]) == col_id


@pytest.mark.asyncio
async def test_workflows_and_node_pool_patch_null_description_clears_field() -> None:
    ctx = _make_ctx()
    wf = _simple_workflow(ctx)
    pool_node = NodePool(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        node_type="agent",
        name="Helper Agent",
        description="Remove me",
        config={"label": "Helper"},
        tags=[],
        version=1,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    wf_db = _FakeDb(scalar_values=[wf])
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: wf_db

    with (
        patch(
            "app.api.v1.workflows.upsert_workflow_catalog",
            new=AsyncMock(),
        ),
        patch(
            "app.api.v1.workflows.resolve_workflow_pool_nodes",
            new=AsyncMock(return_value=wf.definition),
        ),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            wf_resp = await client.patch(
                f"/api/v1/workflows/{wf.id}",
                json={"description": None},
            )

    assert wf_resp.status_code == 200
    assert wf.description is None
    assert wf_resp.json()["description"] is None

    pool_db = _FakeDb(scalar_values=[pool_node])
    app.dependency_overrides[get_tenant_db] = lambda: pool_db

    with patch("app.api.v1.node_pool.upsert_pool_node_catalog", new=AsyncMock()):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            pool_resp = await client.patch(
                f"/api/v1/node-pool/{pool_node.id}",
                json={"description": None},
            )

    assert pool_resp.status_code == 200
    assert pool_node.description is None
    assert pool_resp.json()["description"] is None
    assert pool_node.version == 2


@pytest.mark.asyncio
async def test_stream_sets_rls_context_and_premature_end_is_not_completed() -> None:
    ctx = _make_ctx()
    wf = _simple_workflow(ctx)
    req_db = _FakeDb(scalar_values=[wf])
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: req_db

    persisted_run = ExecutionRun(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        workflow_id=wf.id,
        status="running",
        input_payload={},
        started_at=datetime.now(UTC),
    )
    runtime_db = _FakeDb()
    persist_db = _FakeDb(scalar_values=[persisted_run])
    sessions = [runtime_db, persist_db]

    def _next_session_factory():
        db_obj = sessions.pop(0)
        return _fake_session_factory(db_obj)()

    set_rls_calls: list[tuple[Any, UUID]] = []

    async def _record_rls(session: Any, tenant_id: UUID) -> None:
        set_rls_calls.append((session, tenant_id))

    build_runtime_dbs: list[Any] = []

    def _record_build_runtime(session: Any, _ctx: TenantContext):
        build_runtime_dbs.append(session)
        return MagicMock()

    async def _premature_stream(_input, *, thread_id):
        # Verify RLS context was already bound on runtime_db before streaming started
        assert (runtime_db, ctx.tenant_id) in set_rls_calls
        yield {"event": "run_started", "data": {"thread_id": thread_id}}
        # Stream ends without run_completed or human_approval_required

    fake_compiled = MagicMock()
    fake_compiled.astream_events = _premature_stream

    with (
        patch(
            "app.api.v1.executions.resolve_workflow_pool_nodes",
            new=AsyncMock(return_value=wf.definition),
        ),
        patch("app.api.v1.executions._build_runtime", side_effect=_record_build_runtime),
        patch("app.api.v1.executions.compile_workflow", return_value=fake_compiled),
        patch(
            "app.api.v1.executions.get_session_factory",
            return_value=_next_session_factory,
        ),
        patch("app.api.v1.executions.set_tenant_context", side_effect=_record_rls),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                f"/api/v1/workflows/{wf.id}/stream",
                json={"input": {"prompt": "hi"}},
            )

    assert resp.status_code == 200
    assert req_db.committed == 1
    assert build_runtime_dbs == [runtime_db]
    assert set_rls_calls == [(runtime_db, ctx.tenant_id), (persist_db, ctx.tenant_id)]
    assert persisted_run.status != "completed"
    assert persisted_run.status == "failed"
    assert persisted_run.completed_at is not None
