"""Enable RLS on users with email-lookup policy and backfill document_chunks.search_vector.

Revision ID: 0005_users_rls_and_backfill
Revises: 0004_oauth_connections
Create Date: 2026-12-25 14:00:00
"""

from __future__ import annotations

from alembic import op

revision = "0005_users_rls_and_backfill"
down_revision = "0004_oauth_connections"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('ALTER TABLE "users" ENABLE ROW LEVEL SECURITY;')
    op.execute('ALTER TABLE "users" FORCE ROW LEVEL SECURITY;')
    op.execute(
        """
        CREATE POLICY "tenant_isolation_users" ON "users"
        USING (
            tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
            OR (
                NULLIF(current_setting('app.auth_email_lookup', true), '') IS NOT NULL
                AND lower(email) = lower(current_setting('app.auth_email_lookup', true))
            )
        )
        WITH CHECK (
            tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
        );
        """
    )

    op.execute(
        """
        DO $$
        DECLARE
            t RECORD;
        BEGIN
            FOR t IN SELECT id FROM tenants LOOP
                PERFORM set_config('app.current_tenant_id', t.id::text, true);
                UPDATE document_chunks
                SET search_vector = to_tsvector('simple', coalesce(content, ''))
                WHERE search_vector IS NULL;
            END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute('DROP POLICY IF EXISTS "tenant_isolation_users" ON "users";')
    op.execute('ALTER TABLE "users" NO FORCE ROW LEVEL SECURITY;')
    op.execute('ALTER TABLE "users" DISABLE ROW LEVEL SECURITY;')
