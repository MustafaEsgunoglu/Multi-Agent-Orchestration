"""Add node_pool, workflow_node_usages, and catalog_entries with RLS.

Revision ID: 0002_node_pool_and_catalog
Revises: 0001_initial_schema_with_rls
Create Date: 2026-12-17 16:40:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from app.db.rls import build_rls_enable_sql

revision = "0002_node_pool_and_catalog"
down_revision = "0001_initial_schema_with_rls"
branch_labels = None
depends_on = None

NEW_RLS_TABLES: tuple[str, ...] = (
    "node_pool",
    "workflow_node_usages",
    "catalog_entries",
)


def upgrade() -> None:
    op.create_table(
        "node_pool",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("node_type", sa.String(32), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_node_pool_tenant_id", "node_pool", ["tenant_id"])
    op.create_index("ix_node_pool_workspace_id", "node_pool", ["workspace_id"])
    op.create_index("ix_node_pool_node_type", "node_pool", ["node_type"])

    op.create_table(
        "workflow_node_usages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "workflow_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workflows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "pool_node_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("node_pool.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("canvas_node_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workflow_id", "canvas_node_id", name="uq_workflow_node_usages_wf_canvas"),
    )
    op.create_index("ix_workflow_node_usages_tenant_id", "workflow_node_usages", ["tenant_id"])
    op.create_index("ix_workflow_node_usages_workspace_id", "workflow_node_usages", ["workspace_id"])
    op.create_index("ix_workflow_node_usages_workflow_id", "workflow_node_usages", ["workflow_id"])
    op.create_index("ix_workflow_node_usages_pool_node_id", "workflow_node_usages", ["pool_node_id"])

    op.create_table(
        "catalog_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_type", sa.String(24), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("summary_text", sa.Text(), nullable=False),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("embedding", Vector(1536), nullable=True),
        sa.Column("embedding_model", sa.String(120), nullable=True),
        sa.Column("search_vector", postgresql.TSVECTOR(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "tenant_id",
            "workspace_id",
            "entity_type",
            "entity_id",
            name="uq_catalog_entries_scope_entity",
        ),
    )
    op.create_index("ix_catalog_entries_tenant_id", "catalog_entries", ["tenant_id"])
    op.create_index("ix_catalog_entries_workspace_id", "catalog_entries", ["workspace_id"])
    op.create_index("ix_catalog_entries_entity_type", "catalog_entries", ["entity_type"])
    op.create_index("ix_catalog_entries_entity_id", "catalog_entries", ["entity_id"])
    op.create_index(
        "ix_catalog_entries_search_vector",
        "catalog_entries",
        ["search_vector"],
        postgresql_using="gin",
    )

    for table_name in NEW_RLS_TABLES:
        for stmt in build_rls_enable_sql(table_name):
            op.execute(stmt)


def downgrade() -> None:
    for table_name in reversed(NEW_RLS_TABLES):
        op.execute(f'DROP POLICY IF EXISTS "{table_name}_tenant_isolation_policy" ON "{table_name}";')

    for table_name in reversed(NEW_RLS_TABLES):
        op.drop_table(table_name)
