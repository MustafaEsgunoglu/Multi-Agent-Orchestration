"""Add oauth_connections with RLS and mcp_servers.oauth_connection_id FK.

Revision ID: 0004_oauth_connections
Revises: 0003_knowledge_collections_fts
Create Date: 2026-12-20 10:25:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.db.rls import build_rls_enable_sql

revision = "0004_oauth_connections"
down_revision = "0003_knowledge_collections_fts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "oauth_connections",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("authorization_url", sa.Text(), nullable=False),
        sa.Column("token_url", sa.Text(), nullable=False),
        sa.Column("scopes", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("client_id", sa.String(255), nullable=True),
        sa.Column("encrypted_client_secret", sa.Text(), nullable=True),
        sa.Column("encrypted_access_token", sa.Text(), nullable=True),
        sa.Column("encrypted_refresh_token", sa.Text(), nullable=True),
        sa.Column("token_type", sa.String(32), nullable=False, server_default="Bearer"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_oauth_connections_tenant_id", "oauth_connections", ["tenant_id"])
    op.create_index("ix_oauth_connections_workspace_id", "oauth_connections", ["workspace_id"])
    op.create_index("ix_oauth_connections_provider", "oauth_connections", ["provider"])
    op.create_index("ix_oauth_connections_status", "oauth_connections", ["status"])

    for stmt in build_rls_enable_sql("oauth_connections"):
        op.execute(stmt)

    op.add_column(
        "mcp_servers",
        sa.Column("oauth_connection_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_mcp_servers_oauth_connection_id",
        "mcp_servers",
        "oauth_connections",
        ["oauth_connection_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_mcp_servers_oauth_connection_id", "mcp_servers", ["oauth_connection_id"])


def downgrade() -> None:
    op.drop_index("ix_mcp_servers_oauth_connection_id", table_name="mcp_servers")
    op.drop_constraint("fk_mcp_servers_oauth_connection_id", "mcp_servers", type_="foreignkey")
    op.drop_column("mcp_servers", "oauth_connection_id")

    op.execute(
        'DROP POLICY IF EXISTS "oauth_connections_tenant_isolation_policy" ON "oauth_connections";'
    )
    op.drop_table("oauth_connections")
