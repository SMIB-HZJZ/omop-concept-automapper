"""A source vocabulary keeps its confidence threshold (it was a per-browser setting). Auto-map and
AI suggest use it, and a below-threshold pick whose confidence reaches it counts as waiting in
Review, so lowering the threshold sends earlier picks to Review and raising it takes them back.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-04
"""

from app.core.migration_sql import run_sql

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql(
        """
        ALTER TABLE source_vocabulary
            ADD COLUMN IF NOT EXISTS confidence_threshold SMALLINT NOT NULL DEFAULT 8
                CHECK (confidence_threshold BETWEEN 1 AND 10);
        """
    )


def downgrade() -> None:
    run_sql("ALTER TABLE source_vocabulary DROP COLUMN IF EXISTS confidence_threshold;")
