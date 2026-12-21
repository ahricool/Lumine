"""Keep SSH deployment credentials outside Host snapshots and audit logs."""

from alembic import op

revision = "0006_workers"
down_revision = "0005_delivery"


def upgrade():
    op.execute("""
        CREATE TABLE worker_deployments (
            host_id integer PRIMARY KEY REFERENCES hosts,
            username text NOT NULL,
            host_key text NOT NULL,
            password_ciphertext bytea NOT NULL,
            origin text NOT NULL,
            codex_path text NOT NULL,
            state text NOT NULL CHECK(state IN ('queued','deploying','connecting','ready','failed')),
            target text NOT NULL,
            installed text,
            token_hash text,
            pending_hash text,
            error text,
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        ALTER TABLE worker_links ADD COLUMN revision text;
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS(SELECT FROM worker_deployments) THEN
                RAISE EXCEPTION 'Cannot discard managed Worker credentials';
            END IF;
        END $$;
        ALTER TABLE worker_links DROP COLUMN revision;
        DROP TABLE worker_deployments;
    """)
