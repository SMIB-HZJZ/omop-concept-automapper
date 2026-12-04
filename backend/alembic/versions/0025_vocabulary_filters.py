"""A source vocabulary keeps its target filters (domains, OMOP vocabularies, how strictly they
apply), set in the Auto-map settings and used as the Map panel's starting filters. An admin can
lock them, so mappers search and ask AI suggest within them.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-04
"""

from app.core.migration_sql import run_sql

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql(
        """
        ALTER TABLE source_vocabulary
            ADD COLUMN IF NOT EXISTS target_domains TEXT[] NOT NULL DEFAULT '{}',
            ADD COLUMN IF NOT EXISTS target_vocabularies TEXT[] NOT NULL DEFAULT '{}',
            ADD COLUMN IF NOT EXISTS domain_mode TEXT NOT NULL DEFAULT 'prefer'
                CHECK (domain_mode IN ('restrict', 'prefer', 'all')),
            ADD COLUMN IF NOT EXISTS filters_locked BOOLEAN NOT NULL DEFAULT false;
        """
    )


def downgrade() -> None:
    run_sql(
        """
        ALTER TABLE source_vocabulary
            DROP COLUMN IF EXISTS filters_locked,
            DROP COLUMN IF EXISTS domain_mode,
            DROP COLUMN IF EXISTS target_vocabularies,
            DROP COLUMN IF EXISTS target_domains;
        """
    )
