"""Two thresholds per vocabulary: the confidence threshold ("accept from") decides what auto-map
accepts (queued for Review, or mapped in commit mode) and AI suggest's verdict; review_from decides
from which confidence a pick under it still waits in Review. Existing vocabularies keep their
behaviour (review_from = their threshold); new ones start at 5.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-04
"""

from app.core.migration_sql import run_sql

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql(
        """
        ALTER TABLE source_vocabulary
            ADD COLUMN IF NOT EXISTS review_from SMALLINT NOT NULL DEFAULT 5
                CHECK (review_from BETWEEN 1 AND 10);
        UPDATE source_vocabulary SET review_from = confidence_threshold;
        """
    )


def downgrade() -> None:
    run_sql("ALTER TABLE source_vocabulary DROP COLUMN IF EXISTS review_from;")
