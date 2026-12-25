"""Tests for Node Pool CRUD API, live workflow/execution resolution, and catalog hooks."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.sql.dml import Delete
from sqlalchemy.sql.selectable import Select

from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import (
    ApiKey,
    CatalogEntry,
    ExecutionRun,
    NodePool,
    Workflow,
    WorkflowNodeUsage,
)
from app.db.rls import get_tenant_db
from app.main import app, create_app


class _FakeScalarSequence:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return list(self._items)

    def first(self) -> Any | None:
        return self._items[0] if self._items else None


class _FakeResult:
    def __init__(self, rows: list[Any], scalars: list[Any] | None = None) -> None:
        self._rows = rows
        self._scalars = scalars if scalars is not None else rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def scalars(self) -> _FakeScalarSequence:
        return _FakeScalarSequence(self._scalars)

    def scalar(self) -> Any | None:
        return self._scalars[0] if self._scalars else None


class InMemoryTenantSession:
    """In-memory AsyncSession double supporting NodePool, Workflow, Usage, and Catalog queries."""

    def __init__(self) -> None:
        self.node_pool: list[NodePool] = []
        self.workflows: list[Workflow] = []
        self.usages: list[WorkflowNodeUsage] = []
        self.catalog_entries: list[CatalogEntry] = []
        self.api_keys: list[ApiKey] = []
        self.execution_runs: list[ExecutionRun] = []
        self.run_steps: list[Any] = []

    def add(self, obj: Any) -> None:
        now = datetime.now(UTC)
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if getattr(obj, "updated_at", None) is None:
            obj.updated_at = now

        if isinstance(obj, NodePool):
            if getattr(obj, "version", None) is None:
                obj.version = 1
            if getattr(obj, "tags", None) is None:
                obj.tags = []
            self.node_pool.append(obj)
        elif isinstance(obj, Workflow):
            if getattr(obj, "version", None) is None:
                obj.version = 1
            if getattr(obj, "is_active", None) is None:
                obj.is_active = True
            self.workflows.append(obj)
        elif isinstance(obj, WorkflowNodeUsage):
            self.usages.append(obj)
        elif isinstance(obj, CatalogEntry):
            self.catalog_entries.append(obj)
        elif isinstance(obj, ExecutionRun):
            self.execution_runs.append(obj)
        else:
            self.run_steps.append(obj)

    async def delete(self, obj: Any) -> None:
        if isinstance(obj, NodePool):
            self.node_pool = [r for r in self.node_pool if r.id != obj.id]
            self.usages = [u for u in self.usages if u.pool_node_id != obj.id]
        elif isinstance(obj, Workflow):
            self.workflows = [r for r in self.workflows if r.id != obj.id]
            self.usages = [u for u in self.usages if u.workflow_id != obj.id]
        elif isinstance(obj, WorkflowNodeUsage):
            self.usages = [u for u in self.usages if u.id != obj.id]
        elif isinstance(obj, CatalogEntry):
            self.catalog_entries = [c for c in self.catalog_entries if c.id != obj.id]

    async def flush(self) -> None:
        now = datetime.now(UTC)
        for item in (*self.node_pool, *self.workflows, *self.catalog_entries):
            item.updated_at = now

    def begin(self) -> Any:
        class _NoopTx:
            async def __aenter__(self) -> None:
                return None

            async def __aexit__(self, *args: Any) -> None:
                return None

        return _NoopTx()

    async def commit(self) -> None:
        await self.flush()

    async def scalar(self, stmt: Any) -> Any | None:
        res = await self.execute(stmt)
        return res.scalar()

    async def scalars(self, stmt: Any) -> _FakeScalarSequence:
        res = await self.execute(stmt)
        return res.scalars()

    async def execute(self, stmt: Any) -> _FakeResult:
        compiled = stmt.compile()
        params = compiled.params

        if isinstance(stmt, Delete):
            table_name = stmt.table.name
            if table_name == "workflow_node_usages":
                wf_id = self._param(params, "workflow_id")
                pool_id = self._param(params, "pool_node_id")
                tenant_id = self._param(params, "tenant_id")
                workspace_id = self._param(params, "workspace_id")
                self.usages = [
                    u
                    for u in self.usages
                    if not (
                        (wf_id is None or u.workflow_id == wf_id)
                        and (pool_id is None or u.pool_node_id == pool_id)
                        and (tenant_id is None or u.tenant_id == tenant_id)
                        and (workspace_id is None or u.workspace_id == workspace_id)
                    )
                ]
            elif table_name == "catalog_entries":
                tenant_id = self._param(params, "tenant_id")
                workspace_id = self._param(params, "workspace_id")
                entity_type = self._param(params, "entity_type")
                entity_id = self._param(params, "entity_id")
                self.catalog_entries = [
                    c
                    for c in self.catalog_entries
                    if not (
                        (tenant_id is None or c.tenant_id == tenant_id)
                        and (workspace_id is None or c.workspace_id == workspace_id)
                        and (entity_type is None or c.entity_type == entity_type)
                        and (entity_id is None or c.entity_id == entity_id)
                    )
                ]
            return _FakeResult([])

        if isinstance(stmt, Select):
            from_tables = self._collect_from_tables(stmt.get_final_froms())
            tenant_id = self._param(params, "tenant_id")
            workspace_id = self._param(params, "workspace_id")

            # Join query in _attach_usages: workflow_node_usages JOIN workflows
            if "workflow_node_usages" in from_tables and "workflows" in from_tables:
                pool_ids = self._param_seq(params, "pool_node_id")
                wf_by_id = {
                    w.id: w
                    for w in self.workflows
                    if (tenant_id is None or w.tenant_id == tenant_id)
                    and (workspace_id is None or w.workspace_id == workspace_id)
                }
                rows = []
                for u in self.usages:
                    if tenant_id is not None and u.tenant_id != tenant_id:
                        continue
                    if workspace_id is not None and u.workspace_id != workspace_id:
                        continue
                    if pool_ids is not None and u.pool_node_id not in pool_ids:
                        continue
                    wf = wf_by_id.get(u.workflow_id)
                    if wf is not None:
                        rows.append((u.pool_node_id, wf.id, wf.name))
                return _FakeResult(rows)

            if from_tables == ["node_pool"]:
                id_eq = self._param(params, "id")
                id_in = self._param_seq(params, "id")
                node_type = self._param(params, "node_type")
                name_like = self._param(params, "name")
                matched = []
                for row in self.node_pool:
                    if tenant_id is not None and row.tenant_id != tenant_id:
                        continue
                    if workspace_id is not None and row.workspace_id != workspace_id:
                        continue
                    if id_eq is not None and row.id != id_eq:
                        continue
                    if id_in is not None and row.id not in id_in:
                        continue
                    if node_type is not None and row.node_type != node_type:
                        continue
                    if name_like is not None:
                        needle = str(name_like).strip("%").lower()
                        hay = f"{row.name} {row.description or ''}".lower()
                        if needle not in hay:
                            continue
                    matched.append(row)
                matched.sort(key=lambda r: r.updated_at, reverse=True)
                cols = list(stmt.selected_columns)
                if len(cols) == 1 and cols[0].name == "id":
                    return _FakeResult([r.id for r in matched])
                if len(cols) == 2 and [c.name for c in cols] == ["id", "node_type"]:
                    return _FakeResult([(r.id, r.node_type) for r in matched])
                return _FakeResult(matched)

            if from_tables == ["workflows"]:
                id_eq = self._param(params, "id")
                id_in = self._param_seq(params, "id")
                matched = []
                for wf in self.workflows:
                    if tenant_id is not None and wf.tenant_id != tenant_id:
                        continue
                    if workspace_id is not None and wf.workspace_id != workspace_id:
                        continue
                    if id_eq is not None and wf.id != id_eq:
                        continue
                    if id_in is not None and wf.id not in id_in:
                        continue
                    matched.append(wf)
                matched.sort(key=lambda r: r.updated_at, reverse=True)
                return _FakeResult(matched)

            if from_tables == ["workflow_node_usages"]:
                pool_id = self._param(params, "pool_node_id")
                matched = [
                    u
                    for u in self.usages
                    if (tenant_id is None or u.tenant_id == tenant_id)
                    and (workspace_id is None or u.workspace_id == workspace_id)
                    and (pool_id is None or u.pool_node_id == pool_id)
                ]
                cols = list(stmt.selected_columns)
                if len(cols) == 1 and cols[0].name == "workflow_id":
                    seen: list[UUID] = []
                    for u in matched:
                        if u.workflow_id not in seen:
                            seen.append(u.workflow_id)
                    return _FakeResult(seen)
                return _FakeResult(matched)

            if from_tables == ["catalog_entries"]:
                entity_type = self._param(params, "entity_type")
                entity_id = self._param(params, "entity_id")
                matched = [
                    c
                    for c in self.catalog_entries
                    if (tenant_id is None or c.tenant_id == tenant_id)
                    and (workspace_id is None or c.workspace_id == workspace_id)
                    and (entity_type is None or c.entity_type == entity_type)
                    and (entity_id is None or c.entity_id == entity_id)
                ]
                return _FakeResult(matched)

            if from_tables == ["api_keys"]:
                return _FakeResult([])

            if from_tables == ["execution_runs"]:
                id_eq = self._param(params, "id")
                matched = [
                    r
                    for r in self.execution_runs
                    if (tenant_id is None or r.tenant_id == tenant_id)
                    and (workspace_id is None or r.workspace_id == workspace_id)
                    and (id_eq is None or r.id == id_eq)
                ]
                return _FakeResult(matched)

        return _FakeResult([])

    @classmethod
    def _collect_from_tables(cls, froms: Any) -> list[str]:
        names: list[str] = []
        for item in froms:
            name = getattr(item, "name", None)
            if isinstance(name, str):
                names.append(name)
            else:
                left = getattr(item, "left", None)
                right = getattr(item, "right", None)
                sub = [x for x in (left, right) if x is not None]
                if sub:
                    names.extend(cls._collect_from_tables(sub))
        return names

    @staticmethod
    def _param(params: dict[str, Any], prefix: str) -> Any | None:
        for k, v in params.items():
            if (k == prefix or k.startswith(f"{prefix}_")) and not isinstance(v, (list, tuple, set)):
                return v
        return None

    @staticmethod
    def _param_seq(params: dict[str, Any], prefix: str) -> set[Any] | None:
        for k, v in params.items():
            if (k == prefix or k.startswith(f"{prefix}_")) and isinstance(v, (list, tuple, set)):
                return set(v)
        return None


def _make_ctx() -> TenantContext:
    return TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )


def _override_deps(ctx: TenantContext, db: InMemoryTenantSession) -> None:
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx

    async def _db_override():
        yield db

    app.dependency_overrides[get_tenant_db] = _db_override


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_node_pool_requires_authentication() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/node-pool")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_node_pool_crud_validation_search_usages_and_safe_delete() -> None:
    ctx = _make_ctx()
    other_ctx = _make_ctx()
    db = InMemoryTenantSession()
    _override_deps(ctx, db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Validation error (422) on invalid node config
        bad_resp = await client.post(
            "/api/v1/node-pool",
            json={
                "node_type": "agent",
                "name": "Bad Agent",
                "config": {"label": "Bad Agent", "temperature": 9.9},
            },
        )
        assert bad_resp.status_code == 422

        # 2. Create supervisor pool node (managed_agent_ids stripped) & agent pool node
        sup_resp = await client.post(
            "/api/v1/node-pool",
            json={
                "node_type": "supervisor",
                "name": "Lead Supervisor",
                "description": "Coordinates research and writing",
                "tags": ["orchestrator"],
                "config": {
                    "label": "Lead Supervisor",
                    "provider": "openai",
                    "model": "gpt-4o",
                    "system_prompt": "Coordinate specialists.",
                    "managed_agent_ids": ["temp_local_agent"],
                },
            },
        )
        assert sup_resp.status_code == 201
        sup_pool = sup_resp.json()
        assert sup_pool["version"] == 1
        assert sup_pool["config"]["managed_agent_ids"] == []
        assert sup_pool["usage_count"] == 0
        assert sup_pool["used_in_workflows"] == []

        agent_resp = await client.post(
            "/api/v1/node-pool",
            json={
                "node_type": "agent",
                "name": "SEO Researcher",
                "description": "Finds keyword gaps",
                "tags": ["seo", "research"],
                "config": {
                    "label": "SEO Researcher",
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "system_prompt": "Initial SEO prompt",
                    "rag_enabled": False,
                },
            },
        )
        assert agent_resp.status_code == 201
        agent_pool = agent_resp.json()
        agent_pool_id = agent_pool["id"]
        sup_pool_id = sup_pool["id"]

        # Catalog entries should have been indexed
        assert {c.entity_type for c in db.catalog_entries} == {"pool_node"}
        assert len(db.catalog_entries) == 2

        # 3. Create a workflow referencing sup once and agent twice (tests usage deduplication)
        wf_resp = await client.post(
            "/api/v1/workflows",
            json={
                "name": "Content Pipeline",
                "description": "Automated SEO content creation",
                "definition": {
                    "schema_version": "1.0",
                    "nodes": [
                        {
                            "id": "start_1",
                            "type": "start",
                            "position": {"x": 0, "y": 0},
                            "data": {"label": "Start"},
                        },
                        {
                            "id": "sup_1",
                            "type": "supervisor",
                            "position": {"x": 200, "y": 0},
                            "pool_node_id": sup_pool_id,
                            "data": {
                                "label": "Snapshot Sup",
                                "provider": "deepseek",
                                "model": "deepseek-chat",
                                "system_prompt": "Old sup prompt",
                                "managed_agent_ids": ["agent_1", "agent_2"],
                            },
                        },
                        {
                            "id": "agent_1",
                            "type": "agent",
                            "position": {"x": 400, "y": 0},
                            "pool_node_id": agent_pool_id,
                            "data": {
                                "label": "Snapshot Agent",
                                "provider": "deepseek",
                                "model": "deepseek-chat",
                                "system_prompt": "Old agent prompt",
                            },
                        },
                        {
                            "id": "agent_2",
                            "type": "agent",
                            "position": {"x": 400, "y": 150},
                            "pool_node_id": agent_pool_id,
                            "data": {
                                "label": "Snapshot Agent 2",
                                "provider": "deepseek",
                                "model": "deepseek-chat",
                                "system_prompt": "Old agent prompt 2",
                            },
                        },
                        {
                            "id": "end_1",
                            "type": "end",
                            "position": {"x": 600, "y": 0},
                            "data": {"label": "End"},
                        },
                    ],
                    "edges": [
                        {"id": "e1", "source": "start_1", "target": "sup_1"},
                        {"id": "e2", "source": "sup_1", "target": "agent_1"},
                        {"id": "e3", "source": "sup_1", "target": "agent_2"},
                        {"id": "e4", "source": "agent_1", "target": "end_1"},
                        {"id": "e5", "source": "agent_2", "target": "end_1"},
                    ],
                },
            },
        )
        assert wf_resp.status_code == 201
        workflow_id = wf_resp.json()["id"]
        assert len(db.usages) == 3
        assert any(c.entity_type == "workflow" and str(c.entity_id) == workflow_id for c in db.catalog_entries)

        # 4. GET /api/v1/node-pool returns deduplicated usage_count & used_in_workflows and supports q / node_type filters
        list_resp = await client.get("/api/v1/node-pool")
        assert list_resp.status_code == 200
        all_items = {item["id"]: item for item in list_resp.json()}
        assert all_items[agent_pool_id]["usage_count"] == 1
        assert all_items[agent_pool_id]["used_in_workflows"] == [
            {"workflow_id": workflow_id, "workflow_name": "Content Pipeline"}
        ]

        filtered_resp = await client.get("/api/v1/node-pool", params={"q": "keyword", "node_type": "agent"})
        assert filtered_resp.status_code == 200
        assert [i["id"] for i in filtered_resp.json()] == [agent_pool_id]

        # 5. PATCH /api/v1/node-pool/{id} increments version and live-resolves in GET /workflows & GET /workflows/{id}
        patch_resp = await client.patch(
            f"/api/v1/node-pool/{agent_pool_id}",
            json={
                "name": "SEO Researcher v2",
                "config": {
                    "label": "SEO Researcher v2",
                    "provider": "openai",
                    "model": "gpt-4o",
                    "system_prompt": "Live updated SEO prompt",
                    "rag_enabled": True,
                    "rag_top_k": 9,
                },
            },
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()
        assert patched["version"] == 2
        assert patched["usage_count"] == 1

        # GET /api/v1/node-pool/{id} returns same usages
        get_pool_resp = await client.get(f"/api/v1/node-pool/{agent_pool_id}")
        assert get_pool_resp.status_code == 200
        assert get_pool_resp.json()["usage_count"] == 1

        # Cross-tenant isolation check
        _override_deps(other_ctx, db)
        other_get = await client.get(f"/api/v1/node-pool/{agent_pool_id}")
        assert other_get.status_code == 404
        _override_deps(ctx, db)

        # GET /workflows/{id} and GET /workflows both return live-resolved config
        get_wf_resp = await client.get(f"/api/v1/workflows/{workflow_id}")
        assert get_wf_resp.status_code == 200
        nodes_by_id = {n["id"]: n for n in get_wf_resp.json()["definition"]["nodes"]}
        assert nodes_by_id["agent_1"]["pool_node_id"] == agent_pool_id
        assert nodes_by_id["agent_1"]["data"]["label"] == "SEO Researcher v2"
        assert nodes_by_id["agent_1"]["data"]["model"] == "gpt-4o"
        assert nodes_by_id["agent_1"]["data"]["rag_enabled"] is True
        assert nodes_by_id["agent_1"]["data"]["rag_top_k"] == 9
        assert nodes_by_id["sup_1"]["data"]["managed_agent_ids"] == ["agent_1", "agent_2"]

        list_wf_resp = await client.get("/api/v1/workflows")
        assert list_wf_resp.status_code == 200
        listed_nodes = {n["id"]: n for n in list_wf_resp.json()[0]["definition"]["nodes"]}
        assert listed_nodes["agent_1"]["data"]["label"] == "SEO Researcher v2"

        # Verify ORM workflow.definition was NOT mutated on GET
        orm_wf = next(w for w in db.workflows if str(w.id) == workflow_id)
        orm_agent = next(n for n in orm_wf.definition["nodes"] if n["id"] == "agent_1")
        assert orm_agent["data"]["label"] == "Snapshot Agent"

        # 6. DELETE /api/v1/node-pool/{sup_pool_id} materializes pool config & preserves managed_agent_ids
        del_sup_resp = await client.delete(f"/api/v1/node-pool/{sup_pool_id}")
        assert del_sup_resp.status_code == 204

        orm_sup = next(n for n in orm_wf.definition["nodes"] if n["id"] == "sup_1")
        assert orm_sup["pool_node_id"] is None
        assert orm_sup["data"]["label"] == "Lead Supervisor"
        assert orm_sup["data"]["provider"] == "openai"
        assert orm_sup["data"]["managed_agent_ids"] == ["agent_1", "agent_2"]

        # Catalog entry for deleted pool node is removed
        assert not any(
            c.entity_type == "pool_node" and str(c.entity_id) == sup_pool_id
            for c in db.catalog_entries
        )

        # 7. PATCH and DELETE workflow update/remove catalog entries and usages
        wf_patch_resp = await client.patch(
            f"/api/v1/workflows/{workflow_id}",
            json={"name": "Content Pipeline Renamed"},
        )
        assert wf_patch_resp.status_code == 200
        assert wf_patch_resp.json()["name"] == "Content Pipeline Renamed"
        wf_catalog = next(
            c for c in db.catalog_entries if c.entity_type == "workflow" and str(c.entity_id) == workflow_id
        )
        assert wf_catalog.title == "Content Pipeline Renamed"

        wf_del_resp = await client.delete(f"/api/v1/workflows/{workflow_id}")
        assert wf_del_resp.status_code == 204
        assert not any(
            c.entity_type == "workflow" and str(c.entity_id) == workflow_id
            for c in db.catalog_entries
        )

        # 8. GET missing pool node returns 404
        missing_resp = await client.get(f"/api/v1/node-pool/{sup_pool_id}")
        assert missing_resp.status_code == 404


@pytest.mark.asyncio
async def test_execution_endpoints_resolve_live_pool_nodes(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _make_ctx()
    db = InMemoryTenantSession()
    _override_deps(ctx, db)

    pool_id = uuid4()
    wf_id = uuid4()
    run_id = uuid4()
    now = datetime.now(UTC)

    db.node_pool.append(
        NodePool(
            id=pool_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            node_type="agent",
            name="Live Pool Agent",
            description="Live description",
            config={
                "label": "Live Pool Agent",
                "provider": "openai",
                "model": "gpt-4o",
                "system_prompt": "Live system prompt",
            },
            tags=[],
            version=2,
            created_at=now,
            updated_at=now,
        )
    )
    db.workflows.append(
        Workflow(
            id=wf_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            name="Exec Workflow",
            description=None,
            definition={
                "schema_version": "1.0",
                "nodes": [
                    {"id": "s", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
                    {
                        "id": "a1",
                        "type": "agent",
                        "position": {"x": 200, "y": 0},
                        "pool_node_id": str(pool_id),
                        "data": {"label": "Stale Snapshot", "provider": "deepseek", "model": "deepseek-chat"},
                    },
                    {"id": "e", "type": "end", "position": {"x": 400, "y": 0}, "data": {"label": "End"}},
                ],
                "edges": [
                    {"id": "e1", "source": "s", "target": "a1"},
                    {"id": "e2", "source": "a1", "target": "e"},
                ],
            },
            version=1,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
    )
    db.execution_runs.append(
        ExecutionRun(
            id=run_id,
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            workflow_id=wf_id,
            status="waiting_for_approval",
            input_payload={"task": "hello"},
            output_payload=None,
            total_tokens=0,
            created_at=now,
            updated_at=now,
        )
    )

    captured_defs: list[Any] = []

    class _FakeCompiled:
        async def ainvoke(self, input_data: dict[str, Any], *, thread_id: str) -> Any:
            return SimpleNamespace(
                status="completed",
                output={"ok": True},
                interrupt_payload=None,
                total_tokens=10,
                total_cost_usd=0.001,
                step_metrics=[],
            )

        async def astream_events(self, input_data: dict[str, Any], *, thread_id: str):
            yield {"event": "done", "data": {"ok": True}}

        async def aresume(self, resume_payload: dict[str, Any], *, thread_id: str) -> Any:
            return SimpleNamespace(
                status="completed",
                output={"resumed": True},
                interrupt_payload=None,
                total_tokens=5,
                total_cost_usd=0.0005,
                step_metrics=[],
            )

    def _fake_compile(definition: Any, runtime: Any, checkpointer: Any = None) -> _FakeCompiled:
        captured_defs.append(definition)
        return _FakeCompiled()

    class _FakeSessionCM:
        async def __aenter__(self) -> InMemoryTenantSession:
            return db

        async def __aexit__(self, *args: Any) -> None:
            return None

    async def _noop_set_tenant_context(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr("app.api.v1.executions.compile_workflow", _fake_compile)
    monkeypatch.setattr("app.api.v1.executions.get_session_factory", lambda: (lambda: _FakeSessionCM()))
    monkeypatch.setattr("app.api.v1.executions.set_tenant_context", _noop_set_tenant_context)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        exec_resp = await client.post(f"/api/v1/workflows/{wf_id}/execute", json={"input": {"task": "hi"}})
        assert exec_resp.status_code == 201

        stream_resp = await client.post(f"/api/v1/workflows/{wf_id}/stream", json={"input": {"task": "hi"}})
        assert stream_resp.status_code == 200

        resume_resp = await client.post(f"/api/v1/runs/{run_id}/resume", json={"action": "approve"})
        assert resume_resp.status_code == 200

    assert len(captured_defs) == 3
    for compiled_def in captured_defs:
        agent_node = next(n for n in compiled_def.nodes if n.id == "a1")
        assert agent_node.data.label == "Live Pool Agent"
        assert agent_node.data.model == "gpt-4o"
        assert agent_node.data.system_prompt == "Live system prompt"


@pytest.mark.asyncio
async def test_lifespan_catalog_backfill_is_best_effort_and_syncs_workspaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id = uuid4()
    workspace_id = uuid4()
    synced_contexts: list[TenantContext] = []
    set_tenants: list[UUID] = []

    class _FakeBeginCtx:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

    class _FakeSession:
        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

        def begin(self) -> _FakeBeginCtx:
            return _FakeBeginCtx()

        async def execute(self, stmt: Any) -> _FakeResult:
            return _FakeResult([(tenant_id, workspace_id)])

        async def scalars(self, stmt: Any) -> _FakeResult:
            sql = str(stmt)
            if "workspaces" in sql:
                return _FakeResult([workspace_id])
            return _FakeResult([tenant_id])

    async def _fake_set_tenant_context(session: Any, tid: UUID) -> None:
        set_tenants.append(tid)

    async def _fake_ensure_catalog_synced(db: Any, ctx: TenantContext) -> int:
        synced_contexts.append(ctx)
        return 1

    monkeypatch.setattr("app.main.get_session_factory", lambda: (lambda: _FakeSession()))
    monkeypatch.setattr("app.main.set_tenant_context", _fake_set_tenant_context)
    monkeypatch.setattr("app.main.ensure_catalog_synced", _fake_ensure_catalog_synced)

    test_app = create_app()
    async with test_app.router.lifespan_context(test_app):
        pass

    assert set_tenants == [tenant_id]
    assert len(synced_contexts) == 1
    assert synced_contexts[0].tenant_id == tenant_id
    assert synced_contexts[0].workspace_id == workspace_id

    # Failure during startup DB connection must not crash app startup
    def _broken_factory():
        raise RuntimeError("DB offline")

    monkeypatch.setattr("app.main.get_session_factory", _broken_factory)
    offline_app = create_app()
    async with offline_app.router.lifespan_context(offline_app):
        pass
