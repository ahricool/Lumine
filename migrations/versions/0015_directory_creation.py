"""Keep creation separate from validation and remember new workspace defaults."""

from alembic import op

revision = "0015_directory_creation"
down_revision = "0014_uninstall"


def upgrade():
    op.execute("""
        ALTER TABLE directory_checks ADD COLUMN create_missing boolean NOT NULL DEFAULT false;
        ALTER TABLE work_directories ADD COLUMN auto_edit boolean NOT NULL DEFAULT false;
    """)


def downgrade():
    op.execute("""
        ALTER TABLE work_directories DROP COLUMN auto_edit;
        ALTER TABLE directory_checks DROP COLUMN create_missing;
    """)
