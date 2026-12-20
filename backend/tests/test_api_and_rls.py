"""Tests for FastAPI endpoints, RLS SQL generation, and auth guards."""

from __future__ import annotations

import importlib
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.db.base import Base
from app.db.models import RLS_PROTECTED_TABLES
from app.db.rls import build_rls_enable_sql
from app.main import app


@pytest.mark.asyncio
async def test_health_endpoint() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_workflow_schema_and_validation_endpoints() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        schema_resp = await client.get("/api/v1/workflows/schema")
        assert schema_resp.status_code == 200
        schema_json = schema_resp.json()
        assert "properties" in schema_json
        assert "nodes" in schema_json["properties"]

        valid_payload = {
            "schema_version": "1.0",
            "nodes": [
                {"id": "s", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
                {"id": "e", "type": "end", "position": {"x": 100, "y": 0}, "data": {"label": "End"}},
            ],
            "edges": [{"id": "e1", "source": "s", "target": "e"}],
        }
        val_resp = await client.post("/api/v1/workflows/validate", json=valid_payload)
        assert val_resp.status_code == 200
        assert val_resp.json()["valid"] is True
        assert val_resp.json()["recursion_limit"] == 25


@pytest.mark.asyncio
async def test_protected_endpoints_reject_unauthenticated_requests() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for path in ("/api/v1/workflows", "/api/v1/api-keys", "/api/v1/auth/me"):
            resp = await client.get(path)
            assert resp.status_code == 401


def test_rls_sql_generation_covers_all_tenant_tables() -> None:
    assert "workflows" in RLS_PROTECTED_TABLES
    assert "api_keys" in RLS_PROTECTED_TABLES
    assert "document_chunks" in RLS_PROTECTED_TABLES
    for table in RLS_PROTECTED_TABLES:
        enable_sql, force_sql, policy_sql = build_rls_enable_sql(table)
        assert f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY;' == enable_sql
        assert f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY;' == force_sql
        assert "app.current_tenant_id" in policy_sql


def test_node_pool_and_catalog_models_and_rls() -> None:
    for table_name in ("node_pool", "workflow_node_usages", "catalog_entries"):
        assert table_name in RLS_PROTECTED_TABLES
        assert table_name in Base.metadata.tables

    node_pool_cols = set(Base.metadata.tables["node_pool"].columns.keys())
    assert {"id", "tenant_id", "workspace_id", "node_type", "name", "description", "config", "tags", "version"}.issubset(
        node_pool_cols
    )

    usage_table = Base.metadata.tables["workflow_node_usages"]
    usage_cols = set(usage_table.columns.keys())
    assert {"id", "tenant_id", "workspace_id", "workflow_id", "pool_node_id", "canvas_node_id"}.issubset(usage_cols)
    assert any(c.name == "uq_workflow_node_usages_wf_canvas" for c in usage_table.constraints)

    catalog_table = Base.metadata.tables["catalog_entries"]
    catalog_cols = set(catalog_table.columns.keys())
    assert {
        "id",
        "tenant_id",
        "workspace_id",
        "entity_type",
        "entity_id",
        "title",
        "summary_text",
        "metadata_json",
        "content_hash",
        "embedding",
        "embedding_model",
        "search_vector",
    }.issubset(catalog_cols)
    assert any(c.name == "uq_catalog_entries_scope_entity" for c in catalog_table.constraints)


def test_settings_openai_api_key_default() -> None:
    assert Settings().openai_api_key is None


def test_alembic_0002_migration_metadata() -> None:
    migration = importlib.import_module("app.db.alembic.versions.0002_node_pool_and_catalog")
    assert migration.revision == "0002_node_pool_and_catalog"
    assert migration.down_revision == "0001_initial_schema_with_rls"
    assert callable(migration.upgrade)
    assert callable(migration.downgrade)


def test_knowledge_collections_and_chunk_fts_models_and_rls() -> None:
    assert "knowledge_collections" in RLS_PROTECTED_TABLES
    assert "knowledge_collections" in Base.metadata.tables

    coll_table = Base.metadata.tables["knowledge_collections"]
    coll_cols = set(coll_table.columns.keys())
    assert {"id", "tenant_id", "workspace_id", "name", "description", "color"}.issubset(coll_cols)
    assert any(c.name == "uq_knowledge_collections_scope_name" for c in coll_table.constraints)

    doc_table = Base.metadata.tables["knowledge_documents"]
    assert "collection_id" in doc_table.columns
    assert doc_table.columns["collection_id"].nullable is True

    chunk_table = Base.metadata.tables["document_chunks"]
    assert "embedding_model" in chunk_table.columns
    assert "search_vector" in chunk_table.columns


def test_alembic_0003_migration_metadata() -> None:
    migration = importlib.import_module("app.db.alembic.versions.0003_knowledge_collections_and_fts")
    assert migration.revision == "0003_knowledge_collections_fts"
    assert migration.down_revision == "0002_node_pool_and_catalog"
    assert callable(migration.upgrade)
    assert callable(migration.downgrade)


def test_oauth_connections_model_and_rls() -> None:
    assert "oauth_connections" in RLS_PROTECTED_TABLES
    assert "oauth_connections" in Base.metadata.tables

    enable_sql, force_sql, policy_sql = build_rls_enable_sql("oauth_connections")
    assert enable_sql == 'ALTER TABLE "oauth_connections" ENABLE ROW LEVEL SECURITY;'
    assert force_sql == 'ALTER TABLE "oauth_connections" FORCE ROW LEVEL SECURITY;'
    assert "app.current_tenant_id" in policy_sql

    oauth_table = Base.metadata.tables["oauth_connections"]
    expected_cols = {
        "id",
        "tenant_id",
        "workspace_id",
        "created_at",
        "updated_at",
        "name",
        "provider",
        "authorization_url",
        "token_url",
        "scopes",
        "client_id",
        "encrypted_client_secret",
        "encrypted_access_token",
        "encrypted_refresh_token",
        "token_type",
        "expires_at",
        "status",
        "last_error",
    }
    assert expected_cols.issubset(set(oauth_table.columns.keys()))
    assert oauth_table.columns["token_type"].default.arg == "Bearer"
    assert oauth_table.columns["status"].default.arg == "pending"
    assert oauth_table.columns["scopes"].default.arg(None) == []
    assert oauth_table.columns["provider"].index is True
    assert oauth_table.columns["status"].index is True

    mcp_table = Base.metadata.tables["mcp_servers"]
    assert "oauth_connection_id" in mcp_table.columns
    col = mcp_table.columns["oauth_connection_id"]
    assert col.nullable is True
    assert col.index is True
    fks = list(col.foreign_keys)
    assert len(fks) == 1
    assert fks[0].target_fullname == "oauth_connections.id"
    assert fks[0].ondelete == "SET NULL"


def test_alembic_0004_migration_metadata() -> None:
    migration = importlib.import_module("app.db.alembic.versions.0004_oauth_connections")
    assert migration.revision == "0004_oauth_connections"
    assert migration.down_revision == "0003_knowledge_collections_fts"
    assert callable(migration.upgrade)
    assert callable(migration.downgrade)
