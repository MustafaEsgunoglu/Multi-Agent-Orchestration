"""Add knowledge_collections with RLS and chunk FTS columns.

Revision ID: 0003_knowledge_collections_and_fts
Revises: 0002_node_pool_and_catalog
Create Date: 2026-12-19 14:45:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.db.rls import build_rls_enable_sql

revision = "0003_knowledge_collections_and_fts"
down_revision = "0002_node_pool_and_catalog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_collections",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("color", sa.String(24), nullable=False, server_default="sky"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "workspace_id", "name", name="uq_knowledge_collections_scope_name"),
    )
    op.create_index("ix_knowledge_collections_tenant_id", "knowledge_collections", ["tenant_id"])
    op.create_index("ix_knowledge_collections_workspace_id", "knowledge_collections", ["workspace_id"])

    for stmt in build_rls_enable_sql("knowledge_collections"):
        op.execute(stmt)

    op.add_column(
        "knowledge_documents",
        sa.Column("collection_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_knowledge_documents_collection_id",
        "knowledge_documents",
        "knowledge_collections",
        ["collection_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_knowledge_documents_collection_id", "knowledge_documents", ["collection_id"])

    op.add_column("document_chunks", sa.Column("embedding_model", sa.String(120), nullable=True))
    op.add_column("document_chunks", sa.Column("search_vector", postgresql.TSVECTOR(), nullable=True))
    op.create_index(
        "ix_document_chunks_search_vector",
        "document_chunks",
        ["search_vector"],
        postgresql_using="gin",
    )
    op.execute(
        "UPDATE document_chunks "
        "SET search_vector = to_tsvector('simple', coalesce(content, '')) "
        "WHERE search_vector IS NULL"
    )


def downgrade() -> None:
    op.drop_index("ix_document_chunks_search_vector", table_name="document_chunks")
    op.drop_column("document_chunks", "search_vector")
    op.drop_column("document_chunks", "embedding_model")

    op.drop_index("ix_knowledge_documents_collection_id", table_name="knowledge_documents")
    op.drop_constraint("fk_knowledge_documents_collection_id", "knowledge_documents", type_="foreignkey")
    op.drop_column("knowledge_documents", "collection_id")

    op.execute(
        'DROP POLICY IF EXISTS "knowledge_collections_tenant_isolation_policy" ON "knowledge_collections";'
    )
    op.drop_table("knowledge_collections")
