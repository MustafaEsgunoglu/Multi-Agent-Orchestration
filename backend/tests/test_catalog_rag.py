"""Tests for persistent hybrid RAG catalog indexer & retriever."""

from __future__ import annotations

import hashlib
import logging
import math
import sys
from datetime import UTC, datetime, timedelta
from types import ModuleType, SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Delete
from sqlalchemy.sql.selectable import Select

from app.core.config import Settings
from app.core.crypto import encrypt_secret
from app.core.tenant import TenantContext
from app.db.models import ApiKey, CatalogEntry, NodePool, Workflow
from app.rag.catalog import (
    CatalogMatch,
    CatalogSearchResult,
    build_pool_node_summary,
    build_workflow_summary,
    delete_catalog_entry,
    ensure_catalog_synced,
    resolve_embedding_config,
    search_catalog,
    upsert_pool_node_catalog,
    upsert_workflow_catalog,
)
from app.rag.retriever import LiteLLMEmbeddingClient


class FakeEmbeddingClient:
    """Deterministic fake EmbeddingClient recording all calls."""

    def __init__(
        self,
        *,
        vectors_by_text: dict[str, list[float]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._vectors_by_text = vectors_by_text or {}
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
            {
                "texts": list(texts),
                "model": model,
                "api_key": api_key,
                "dimensions": dimensions,
            }
        )
        if self._error is not None:
            raise self._error

        dim = dimensions or 1536
        result: list[list[float]] = []
        for text in texts:
            if text in self._vectors_by_text:
                result.append(list(self._vectors_by_text[text]))
            else:
                vec = [0.0] * dim
                vec[0] = 1.0
                result.append(vec)
        return result


def _cosine_distance(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 1.0
    return max(0.0, 1.0 - (dot / (na * nb)))


class _FakeScalarResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return list(self._items)

    def first(self) -> Any | None:
        return self._items[0] if self._items else None


class _FakeExecuteResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def scalars(self) -> _FakeScalarResult:
        items = [r[0] if isinstance(r, tuple) else r for r in self._rows]
        return _FakeScalarResult(items)

    def scalar(self) -> Any:
        if not self._rows:
            return None
        first = self._rows[0]
        return first[0] if isinstance(first, tuple) else first


class FakeCatalogSession:
    """In-memory AsyncSession double supporting ApiKey, NodePool, Workflow, and CatalogEntry queries."""

    def __init__(
        self,
        *,
        api_keys: list[ApiKey] | None = None,
        pool_nodes: list[NodePool] | None = None,
        workflows: list[Workflow] | None = None,
        catalog_entries: list[CatalogEntry] | None = None,
    ) -> None:
        self.api_keys = list(api_keys or [])
        self.pool_nodes = list(pool_nodes or [])
        self.workflows = list(workflows or [])
        self.catalog_entries = list(catalog_entries or [])
        self.executed_sql: list[str] = []
        self.executed_statements: list[Any] = []
        self.flushed = False

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        now = datetime.now(UTC)
        if getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if getattr(obj, "updated_at", None) is None:
            obj.updated_at = now
        if isinstance(obj, CatalogEntry):
            self.catalog_entries.append(obj)

    async def flush(self) -> None:
        self.flushed = True

    async def execute(self, stmt: Any) -> _FakeExecuteResult:
        self.executed_statements.append(stmt)
        compiled = stmt.compile(dialect=postgresql.dialect())
        sql_str = str(compiled)
        params = dict(compiled.params)
        self.executed_sql.append(sql_str)

        if isinstance(stmt, Delete):
            tenant_val = params.get("tenant_id_1")
            workspace_val = params.get("workspace_id_1")
            entity_type_val = params.get("entity_type_1")
            entity_id_val = params.get("entity_id_1")
            self.catalog_entries = [
                e
                for e in self.catalog_entries
                if not (
                    (tenant_val is None or e.tenant_id == tenant_val)
                    and (workspace_val is None or e.workspace_id == workspace_val)
                    and (entity_type_val is None or e.entity_type == entity_type_val)
                    and (entity_id_val is None or e.entity_id == entity_id_val)
                )
            ]
            return _FakeExecuteResult([])

        if not isinstance(stmt, Select):
            return _FakeExecuteResult([])

        # Determine target table from compiled SQL
        if "FROM api_keys" in sql_str:
            rows = self._filter_scoped(self.api_keys, params)
            providers = next((v for k, v in params.items() if "provider" in k), None)
            if isinstance(providers, (list, tuple, set)):
                rows = [r for r in rows if r.provider in providers]
            elif providers is not None:
                rows = [r for r in rows if r.provider == providers]
            rows.sort(
                key=lambda r: getattr(r, "created_at", None) or datetime.min.replace(tzinfo=UTC),
                reverse=True,
            )
            return _FakeExecuteResult(rows)

        if "FROM workflows" in sql_str:
            rows = self._filter_scoped(self.workflows, params)
            return _FakeExecuteResult(rows)

        if "FROM node_pool" in sql_str:
            rows = self._filter_scoped(self.pool_nodes, params)
            return _FakeExecuteResult(rows)

        if "FROM catalog_entries" in sql_str:
            return self._exec_catalog_select(sql_str, params)

        return _FakeExecuteResult([])

    def _filter_scoped(self, items: list[Any], params: dict[str, Any]) -> list[Any]:
        tenant_val = next((v for k, v in params.items() if k.startswith("tenant_id")), None)
        workspace_val = next((v for k, v in params.items() if k.startswith("workspace_id")), None)
        out = []
        for item in items:
            if tenant_val is not None and item.tenant_id != tenant_val:
                continue
            if workspace_val is not None and item.workspace_id != workspace_val:
                continue
            out.append(item)
        return out

    def _exec_catalog_select(self, sql_str: str, params: dict[str, Any]) -> _FakeExecuteResult:
        rows = self._filter_scoped(self.catalog_entries, params)

        entity_type = next((v for k, v in params.items() if k.startswith("entity_type")), None)
        if entity_type is not None:
            rows = [r for r in rows if r.entity_type == entity_type]

        # Handle entity_id == X vs entity_id != X vs entity_id NOT IN (...)
        for key, val in params.items():
            if not key.startswith("entity_id"):
                continue
            if isinstance(val, (list, tuple, set)):
                if "NOT IN" in sql_str or "NOT (catalog_entries.entity_id IN" in sql_str:
                    rows = [r for r in rows if r.entity_id not in val]
                else:
                    rows = [r for r in rows if r.entity_id in val]
            elif f"entity_id != %({key})s" in sql_str or f"entity_id != :{key}" in sql_str:
                rows = [r for r in rows if r.entity_id != val]
            elif f"entity_id = %({key})s" in sql_str or f"entity_id = :{key}" in sql_str:
                rows = [r for r in rows if r.entity_id == val]

        # Count query
        if "count(*)" in sql_str.lower():
            return _FakeExecuteResult([(len(rows),)])

        # Vector cosine similarity query
        if "<=>" in sql_str:
            emb_model = next((v for k, v in params.items() if k.startswith("embedding_model")), None)
            query_vec = next(
                (v for k, v in params.items() if k.startswith("embedding_") and isinstance(v, (list, tuple))),
                None,
            )
            vec_rows = []
            for r in rows:
                if r.embedding is None:
                    continue
                if emb_model is not None and r.embedding_model != emb_model:
                    continue
                dist = _cosine_distance(list(r.embedding), list(query_vec)) if query_vec is not None else 0.0
                vec_rows.append((r, dist))
            vec_rows.sort(key=lambda pair: pair[1])
            limit_val = next((v for k, v in params.items() if k.startswith("param_")), None)
            if isinstance(limit_val, int):
                vec_rows = vec_rows[:limit_val]
            return _FakeExecuteResult(vec_rows)

        # Full-text / ILIKE query
        if "plainto_tsquery" in sql_str or "ILIKE" in sql_str:
            tsq_vals = [v for k, v in params.items() if "plainto_tsquery" in k]
            query_str = tsq_vals[-1] if tsq_vals else ""
            tokens = [t.lower() for t in str(query_str).split() if t.strip()]
            scored: list[tuple[CatalogEntry, float]] = []
            for r in rows:
                haystack = f"{r.title} {r.summary_text}".lower()
                hits = sum(1 for tok in tokens if tok in haystack)
                if hits > 0:
                    rank = hits / max(len(tokens), 1)
                    scored.append((r, rank))
            scored.sort(
                key=lambda pair: (
                    pair[1],
                    getattr(pair[0], "updated_at", None) or datetime.min.replace(tzinfo=UTC),
                ),
                reverse=True,
            )
            limit_val = next((v for k, v in params.items() if k.startswith("param_")), None)
            if isinstance(limit_val, int):
                scored = scored[:limit_val]
            return _FakeExecuteResult(scored)

        # Standard select / backfill ordered by updated_at desc
        if "ORDER BY catalog_entries.updated_at DESC" in sql_str:
            rows.sort(
                key=lambda r: getattr(r, "updated_at", None) or datetime.min.replace(tzinfo=UTC),
                reverse=True,
            )
        limit_val = next((v for k, v in params.items() if k.startswith("param_")), None)
        if isinstance(limit_val, int):
            rows = rows[:limit_val]
        return _FakeExecuteResult(rows)


def _make_ctx() -> TenantContext:
    return TenantContext(
        user_id=uuid4(),
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        role="owner",
    )


def _make_pool_node(
    ctx: TenantContext,
    *,
    name: str = "Research Specialist",
    node_type: str = "agent",
    description: str | None = "Researches technical documentation.",
    tags: list[str] | None = None,
    config: dict[str, Any] | None = None,
) -> NodePool:
    return NodePool(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        node_type=node_type,
        name=name,
        description=description,
        tags=tags if tags is not None else ["research", "rag"],
        config=config
        if config is not None
        else {
            "label": name,
            "provider": "openai",
            "model": "gpt-4o-mini",
            "system_prompt": "You are a thorough research specialist.",
            "rag_enabled": True,
            "rag_top_k": 7,
            "tool_ids": ["web_search"],
            "mcp_server_ids": ["00000000-0000-0000-0000-000000000001"],
        },
        version=1,
    )


def _make_workflow(
    ctx: TenantContext,
    *,
    name: str = "Support Triage Pipeline",
    description: str | None = "Triages customer tickets and routes escalations.",
    pool_node_id: UUID | None = None,
) -> Workflow:
    return Workflow(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name=name,
        description=description,
        definition={
            "schema_version": "1.0",
            "nodes": [
                {"id": "s1", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
                {
                    "id": "r1",
                    "type": "router",
                    "position": {"x": 200, "y": 0},
                    "pool_node_id": str(pool_node_id) if pool_node_id else None,
                    "data": {
                        "label": "Intent Router",
                        "mode": "llm",
                        "routes": [{"key": "billing", "description": "Billing questions"}],
                    },
                },
                {
                    "id": "a1",
                    "type": "agent",
                    "position": {"x": 400, "y": 0},
                    "data": {
                        "label": "Billing Agent",
                        "system_prompt": "Handle invoice and refund questions politely.",
                    },
                },
                {"id": "e1", "type": "end", "position": {"x": 600, "y": 0}, "data": {"label": "End"}},
            ],
            "edges": [
                {"id": "edge_1", "source": "s1", "target": "r1"},
                {"id": "edge_2", "source": "r1", "target": "a1", "condition": "billing"},
                {"id": "edge_3", "source": "a1", "target": "e1"},
            ],
        },
        version=1,
        is_active=True,
    )


def test_build_pool_node_summary_includes_all_relevant_fields_and_truncates_prompt() -> None:
    ctx = _make_ctx()
    long_prompt = "X" * 2000
    agent_node = _make_pool_node(
        ctx,
        name="Compliance Reviewer",
        node_type="agent",
        description="Checks regulatory compliance.",
        tags=["compliance", "legal"],
        config={
            "label": "Compliance Reviewer",
            "provider": "anthropic",
            "model": "claude-3-5-sonnet",
            "system_prompt": long_prompt,
            "rag_enabled": True,
            "rag_top_k": 12,
            "tool_ids": ["policy_lookup"],
            "mcp_server_ids": ["srv-1"],
        },
    )
    summary = build_pool_node_summary(agent_node)
    assert "Compliance Reviewer" in summary
    assert "agent" in summary
    assert "Checks regulatory compliance." in summary
    assert "compliance" in summary and "legal" in summary
    assert "anthropic" in summary and "claude-3-5-sonnet" in summary
    assert "rag_enabled=True" in summary or "True" in summary
    assert "rag_top_k=12" in summary or "12" in summary
    assert "policy_lookup" in summary
    # System prompt must be truncated to <= 1500 chars
    assert "X" * 1500 in summary
    assert "X" * 1501 not in summary
    # Deterministic across calls
    assert build_pool_node_summary(agent_node) == summary

    approval_node = _make_pool_node(
        ctx,
        name="Finance Approval",
        node_type="human_approval",
        description="Requires CFO sign-off.",
        tags=["hitl"],
        config={
            "label": "Finance Approval",
            "prompt_message": "Approve payout above $10k?",
            "timeout_seconds": 3600,
            "allowed_actions": ["approve", "reject"],
        },
    )
    approval_summary = build_pool_node_summary(approval_node)
    assert "human_approval" in approval_summary
    assert "Approve payout above $10k?" in approval_summary
    assert "3600" in approval_summary


def test_build_pool_node_summary_includes_openapi_http_tools_and_oauth_without_secrets() -> None:
    ctx = _make_ctx()
    long_http_desc = "D" * 160
    oauth_openapi_id = str(uuid4())
    oauth_http_id = str(uuid4())
    agent_node = _make_pool_node(
        ctx,
        name="CRM Integration Agent",
        node_type="agent",
        description="Calls external CRM APIs.",
        tags=["crm", "api"],
        config={
            "label": "CRM Integration Agent",
            "provider": "openai",
            "model": "gpt-4o-mini",
            "system_prompt": "Manage CRM contacts.",
            "openapi_tools": [
                {
                    "spec_url": "https://api.example.com/openapi.json",
                    "allowed_operations": ["listContacts", "createContact"],
                    "oauth_connection_id": oauth_openapi_id,
                    "headers": {"Authorization": "Bearer super-secret-openapi-header"},
                }
            ],
            "http_tools": [
                {
                    "name": "fetch_ticket",
                    "method": "GET",
                    "url": "https://support.example.com/api/tickets/{id}",
                    "description": long_http_desc,
                    "oauth_connection_id": oauth_http_id,
                    "headers": {"Authorization": "Bearer super-secret-header"},
                }
            ],
        },
    )
    summary = build_pool_node_summary(agent_node)
    assert "https://api.example.com/openapi.json" in summary
    assert "listContacts" in summary
    assert "createContact" in summary
    assert f"oauth_connection_id={oauth_openapi_id}" in summary

    assert "fetch_ticket" in summary
    assert "GET" in summary
    assert "https://support.example.com/api/tickets/{id}" in summary
    assert "D" * 120 in summary
    assert "D" * 121 not in summary
    assert f"oauth_connection_id={oauth_http_id}" in summary

    assert "Bearer super-secret-header" not in summary
    assert "Bearer super-secret-openapi-header" not in summary


def test_build_pool_node_summary_tool_includes_oauth_connection_id() -> None:
    ctx = _make_ctx()
    oauth_tool_id = str(uuid4())
    tool_node = _make_pool_node(
        ctx,
        name="GitHub PR Tool",
        node_type="tool",
        description="Creates pull requests via OpenAPI.",
        tags=["github", "tool"],
        config={
            "label": "GitHub PR Tool",
            "tool_kind": "openapi",
            "openapi_spec_url": "https://api.github.com/openapi.json",
            "operation_name": "createPullRequest",
            "oauth_connection_id": oauth_tool_id,
        },
    )
    summary = build_pool_node_summary(tool_node)
    assert "Tool Settings:" in summary
    assert f"oauth_connection_id={oauth_tool_id}" in summary


def test_build_workflow_summary_includes_nodes_pool_links_and_edge_conditions() -> None:
    ctx = _make_ctx()
    pool_id = uuid4()
    wf = _make_workflow(ctx, pool_node_id=pool_id)

    summary = build_workflow_summary(wf)
    assert "Support Triage Pipeline" in summary
    assert "Triages customer tickets and routes escalations." in summary
    assert "r1" in summary and "Intent Router" in summary and "router" in summary
    assert str(pool_id) in summary
    assert "a1" in summary and "Billing Agent" in summary
    assert "r1 -> a1 (billing)" in summary
    assert "s1 -> r1" in summary
    assert build_workflow_summary(wf) == summary


@pytest.mark.asyncio
async def test_litellm_embedding_client_passes_dimensions_only_when_not_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_calls: list[dict[str, Any]] = []

    async def fake_aembedding(**kwargs: Any) -> SimpleNamespace:
        captured_calls.append(kwargs)
        return SimpleNamespace(data=[{"embedding": [0.1, 0.2, 0.3]}])

    fake_litellm = ModuleType("litellm")
    fake_litellm.aembedding = fake_aembedding  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litellm", fake_litellm)

    client = LiteLLMEmbeddingClient()
    res1 = await client.aembed(["hello"], model="text-embedding-3-small", api_key="sk-123")
    assert res1 == [[0.1, 0.2, 0.3]]
    assert "dimensions" not in captured_calls[0]

    res2 = await client.aembed(
        ["hello"],
        model="gemini/gemini-embedding-001",
        api_key="gm-123",
        dimensions=1536,
    )
    assert res2 == [[0.1, 0.2, 0.3]]
    assert captured_calls[1]["dimensions"] == 1536
    assert captured_calls[1]["model"] == "gemini/gemini-embedding-001"
    assert captured_calls[1]["api_key"] == "gm-123"


@pytest.mark.asyncio
async def test_resolve_embedding_config_variants_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    other_ctx = _make_ctx()

    # 1. OpenAI BYOK key
    openai_key = ApiKey(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="Workspace OpenAI",
        provider="openai",
        encrypted_key=encrypt_secret("sk-tenant-openai", aad=str(ctx.tenant_id)),
        key_hint="sk-...enai",
    )
    google_key = ApiKey(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="Workspace Google",
        provider="google",
        encrypted_key=encrypt_secret("AIza-tenant-google", aad=str(ctx.tenant_id)),
        key_hint="AIz...ogle",
    )
    other_tenant_openai = ApiKey(
        id=uuid4(),
        tenant_id=other_ctx.tenant_id,
        workspace_id=other_ctx.workspace_id,
        name="Other Tenant OpenAI",
        provider="openai",
        encrypted_key=encrypt_secret("sk-other-tenant", aad=str(other_ctx.tenant_id)),
        key_hint="sk-...nant",
    )

    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key=None))

    # OpenAI BYOK wins over Google BYOK
    db_both = FakeCatalogSession(api_keys=[google_key, openai_key])
    assert await resolve_embedding_config(db_both, ctx) == (  # type: ignore[arg-type]
        "text-embedding-3-small",
        "sk-tenant-openai",
        None,
    )

    # Google BYOK sets dimensions=1536
    db_google = FakeCatalogSession(api_keys=[google_key, other_tenant_openai])
    assert await resolve_embedding_config(db_google, ctx) == (  # type: ignore[arg-type]
        "gemini/gemini-embedding-001",
        "AIza-tenant-google",
        1536,
    )

    # Env fallback when workspace has no OpenAI/Google key
    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key="sk-env-fallback"))
    db_empty = FakeCatalogSession(api_keys=[other_tenant_openai])
    assert await resolve_embedding_config(db_empty, ctx) == (  # type: ignore[arg-type]
        "text-embedding-3-small",
        "sk-env-fallback",
        None,
    )

    # DeepSeek-only (no OpenAI/Google key anywhere) -> None
    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key=None))
    deepseek_key = ApiKey(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="Workspace DeepSeek",
        provider="deepseek",
        encrypted_key=encrypt_secret("ds-only", aad=str(ctx.tenant_id)),
        key_hint="ds-...only",
    )
    db_ds = FakeCatalogSession(api_keys=[deepseek_key, other_tenant_openai])
    assert await resolve_embedding_config(db_ds, ctx) is None  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_upsert_catalog_skips_unchanged_and_reembeds_on_hash_or_model_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    node = _make_pool_node(ctx)
    openai_key = ApiKey(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="OpenAI",
        provider="openai",
        encrypted_key=encrypt_secret("sk-openai", aad=str(ctx.tenant_id)),
        key_hint="sk-...enai",
    )
    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key=None))

    db = FakeCatalogSession(api_keys=[openai_key])
    emb_client = FakeEmbeddingClient()

    # Initial upsert -> calls embed once
    entry = await upsert_pool_node_catalog(db, ctx, node, embedding_client=emb_client)  # type: ignore[arg-type]
    assert len(emb_client.calls) == 1
    assert entry.entity_type == "pool_node"
    assert entry.entity_id == node.id
    assert entry.embedding_model == "text-embedding-3-small"
    assert entry.embedding is not None
    assert entry.search_vector is not None
    expected_hash = hashlib.sha256(build_pool_node_summary(node).encode("utf-8")).hexdigest()
    assert entry.content_hash == expected_hash

    # Second upsert with identical content & same model -> skips aembed
    entry2 = await upsert_pool_node_catalog(db, ctx, node, embedding_client=emb_client)  # type: ignore[arg-type]
    assert entry2 is entry
    assert len(emb_client.calls) == 1

    # Switch workspace key to Google -> embedding_model mismatch triggers re-embed with dimensions=1536
    db.api_keys = [
        ApiKey(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            name="Google",
            provider="google",
            encrypted_key=encrypt_secret("gm-key", aad=str(ctx.tenant_id)),
            key_hint="gm-...key",
        )
    ]
    await upsert_pool_node_catalog(db, ctx, node, embedding_client=emb_client)  # type: ignore[arg-type]
    assert len(emb_client.calls) == 2
    assert emb_client.calls[1]["model"] == "gemini/gemini-embedding-001"
    assert emb_client.calls[1]["dimensions"] == 1536
    assert entry.embedding_model == "gemini/gemini-embedding-001"

    # Change node description -> content_hash changes -> triggers re-embed
    node.description = "Updated description for deeper research."
    await upsert_pool_node_catalog(db, ctx, node, embedding_client=emb_client)  # type: ignore[arg-type]
    assert len(emb_client.calls) == 3


@pytest.mark.asyncio
async def test_upsert_catalog_embedding_failure_is_non_blocking(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ctx = _make_ctx()
    wf = _make_workflow(ctx)
    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key="sk-test-secret-123"))

    db = FakeCatalogSession()
    failing_client = FakeEmbeddingClient(error=RuntimeError("Upstream embedding timeout"))

    with caplog.at_level(logging.WARNING):
        entry = await upsert_workflow_catalog(db, ctx, wf, embedding_client=failing_client)  # type: ignore[arg-type]

    assert entry.entity_type == "workflow"
    assert entry.entity_id == wf.id
    assert entry.embedding is None
    assert entry.embedding_model is None
    assert entry.search_vector is not None
    assert "sk-test-secret-123" not in caplog.text


@pytest.mark.asyncio
async def test_delete_and_ensure_catalog_synced(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _make_ctx()
    other_ctx = _make_ctx()
    wf1 = _make_workflow(ctx, name="WF One")
    wf2 = _make_workflow(ctx, name="WF Two")
    other_wf = _make_workflow(other_ctx, name="Other Tenant WF")
    node1 = _make_pool_node(ctx, name="Node One")

    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key="sk-env"))

    # Pre-seed wf1 with stale embedding_model; wf2 and node1 are missing
    stale_entry = CatalogEntry(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        entity_type="workflow",
        entity_id=wf1.id,
        title=wf1.name,
        summary_text=build_workflow_summary(wf1),
        metadata_json={},
        content_hash=hashlib.sha256(build_workflow_summary(wf1).encode("utf-8")).hexdigest(),
        embedding=[0.5] * 1536,
        embedding_model="gemini/gemini-embedding-001",  # stale vs active openai
        search_vector="dummy",
    )
    db = FakeCatalogSession(
        workflows=[wf1, wf2, other_wf],
        pool_nodes=[node1],
        catalog_entries=[stale_entry],
    )
    emb_client = FakeEmbeddingClient()

    synced_count = await ensure_catalog_synced(db, ctx, embedding_client=emb_client)  # type: ignore[arg-type]
    assert synced_count == 3
    # Other tenant's workflow must NOT be indexed into ctx's catalog
    assert all(e.tenant_id == ctx.tenant_id for e in db.catalog_entries)
    assert all(e.embedding_model == "text-embedding-3-small" for e in db.catalog_entries)

    # Re-running ensure_catalog_synced when up-to-date syncs 0 entries
    synced_again = await ensure_catalog_synced(db, ctx, embedding_client=emb_client)  # type: ignore[arg-type]
    assert synced_again == 0

    await delete_catalog_entry(db, ctx, "workflow", wf1.id)  # type: ignore[arg-type]
    assert all(e.entity_id != wf1.id for e in db.catalog_entries)


@pytest.mark.asyncio
async def test_search_catalog_fallback_mode_exclusion_and_small_catalog_guarantee(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    other_ctx = _make_ctx()
    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key=None))

    now = datetime.now(UTC)
    wf_match = CatalogEntry(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        entity_type="workflow",
        entity_id=uuid4(),
        title="Invoice Classifier",
        summary_text="Workflow: Invoice Classifier\nDescription: Classifies vendor invoices.",
        metadata_json={},
        content_hash="h1",
        updated_at=now - timedelta(minutes=10),
    )
    wf_excluded = CatalogEntry(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        entity_type="workflow",
        entity_id=uuid4(),
        title="Invoice Approval Draft",
        summary_text="Workflow: Invoice Approval Draft\nDescription: Current editing workflow for invoices.",
        metadata_json={},
        content_hash="h2",
        updated_at=now,
    )
    wf_backfill = CatalogEntry(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        entity_type="workflow",
        entity_id=uuid4(),
        title="Onboarding Assistant",
        summary_text="Workflow: Onboarding Assistant\nDescription: Greets new hires.",
        metadata_json={},
        content_hash="h3",
        updated_at=now - timedelta(minutes=1),
    )
    wf_other_tenant = CatalogEntry(
        id=uuid4(),
        tenant_id=other_ctx.tenant_id,
        workspace_id=other_ctx.workspace_id,
        entity_type="workflow",
        entity_id=uuid4(),
        title="Other Tenant Invoice Flow",
        summary_text="Invoice flow in another tenant.",
        metadata_json={},
        content_hash="h4",
        updated_at=now,
    )
    node_match = CatalogEntry(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        entity_type="pool_node",
        entity_id=uuid4(),
        title="Invoice Extractor",
        summary_text="Name: Invoice Extractor\nType: agent\nExtracts line items from invoices.",
        metadata_json={"node_type": "agent"},
        content_hash="n1",
        updated_at=now - timedelta(minutes=5),
    )
    node_backfill = CatalogEntry(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        entity_type="pool_node",
        entity_id=uuid4(),
        title="Slack Notifier",
        summary_text="Name: Slack Notifier\nType: tool\nSends alerts to Slack.",
        metadata_json={"node_type": "tool"},
        content_hash="n2",
        updated_at=now,
    )

    db = FakeCatalogSession(
        catalog_entries=[wf_match, wf_excluded, wf_backfill, wf_other_tenant, node_match, node_backfill]
    )
    emb_client = FakeEmbeddingClient()

    result = await search_catalog(
        db,  # type: ignore[arg-type]
        ctx,
        "invoice",
        top_k_workflows=5,
        top_k_nodes=8,
        exclude_workflow_id=wf_excluded.entity_id,
        embedding_client=emb_client,
    )

    assert isinstance(result, CatalogSearchResult)
    # Fallback mode must NOT call embeddings
    assert emb_client.calls == []

    # Excluded workflow must not appear; other tenant must not appear; small-catalog backfill adds wf_backfill
    wf_ids = [m.entity_id for m in result.workflows]
    assert wf_excluded.entity_id not in wf_ids
    assert wf_other_tenant.entity_id not in wf_ids
    assert wf_ids[0] == wf_match.entity_id
    assert wf_backfill.entity_id in wf_ids
    assert all(isinstance(m, CatalogMatch) for m in result.workflows)

    # Pool nodes: node_match ranked first, node_backfill included by small-catalog guarantee
    node_ids = [m.entity_id for m in result.pool_nodes]
    assert node_ids == [node_match.entity_id, node_backfill.entity_id]


@pytest.mark.asyncio
async def test_search_catalog_skips_backfill_when_catalog_exceeds_small_threshold_and_hybrid_filters_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx()
    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key="sk-hybrid"))

    now = datetime.now(UTC)
    entries: list[CatalogEntry] = []
    # Create 16 workflows (> 15 threshold)
    matching_wf_id = uuid4()
    entries.append(
        CatalogEntry(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            entity_type="workflow",
            entity_id=matching_wf_id,
            title="Customer Churn Predictor",
            summary_text="Predicts churn risk using CRM metrics.",
            metadata_json={},
            content_hash="c0",
            embedding=[1.0, 0.0, 0.0],
            embedding_model="text-embedding-3-small",
            updated_at=now,
        )
    )
    # Stale embedding model entry should NOT participate in cosine search under active openai model
    stale_model_wf_id = uuid4()
    entries.append(
        CatalogEntry(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            entity_type="workflow",
            entity_id=stale_model_wf_id,
            title="Legacy Gemini Flow",
            summary_text="Unrelated archival job.",
            metadata_json={},
            content_hash="c1",
            embedding=[1.0, 0.0, 0.0],
            embedding_model="gemini/gemini-embedding-001",
            updated_at=now - timedelta(minutes=1),
        )
    )
    for i in range(14):
        entries.append(
            CatalogEntry(
                id=uuid4(),
                tenant_id=ctx.tenant_id,
                workspace_id=ctx.workspace_id,
                entity_type="workflow",
                entity_id=uuid4(),
                title=f"Unrelated Flow {i}",
                summary_text=f"Handles internal batch job {i}.",
                metadata_json={},
                content_hash=f"u{i}",
                embedding=[0.0, 1.0, 0.0],
                embedding_model="text-embedding-3-small",
                updated_at=now - timedelta(minutes=2 + i),
            )
        )

    db = FakeCatalogSession(catalog_entries=entries)
    emb_client = FakeEmbeddingClient(vectors_by_text={"churn": [1.0, 0.0, 0.0]})

    result = await search_catalog(
        db,  # type: ignore[arg-type]
        ctx,
        "churn",
        top_k_workflows=5,
        top_k_nodes=8,
        embedding_client=emb_client,
    )

    assert len(emb_client.calls) == 1
    assert any("embedding_model" in sql for sql in db.executed_sql)
    # Vector search hits matching_wf + other openai-model entries up to top_k_workflows,
    # and stale_model_wf_id (different embedding_model) is excluded from cosine comparison.
    wf_ids = [m.entity_id for m in result.workflows]
    assert wf_ids[0] == matching_wf_id
    assert stale_model_wf_id not in wf_ids
    assert len(result.pool_nodes) == 0

    # Also verify > 15 workflows in fallback mode does NOT backfill beyond matching hits
    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key=None))
    fallback_res = await search_catalog(
        db,  # type: ignore[arg-type]
        ctx,
        "churn",
        top_k_workflows=5,
        top_k_nodes=8,
        embedding_client=emb_client,
    )
    assert [m.entity_id for m in fallback_res.workflows] == [matching_wf_id]

    # And when hybrid query embedding fails, search_catalog falls back gracefully to text search
    monkeypatch.setattr("app.rag.catalog.get_settings", lambda: Settings(openai_api_key="sk-hybrid"))
    failing_client = FakeEmbeddingClient(error=RuntimeError("Embedding endpoint down"))
    resilient_res = await search_catalog(
        db,  # type: ignore[arg-type]
        ctx,
        "churn",
        top_k_workflows=5,
        top_k_nodes=8,
        embedding_client=failing_client,
    )
    assert [m.entity_id for m in resilient_res.workflows] == [matching_wf_id]
