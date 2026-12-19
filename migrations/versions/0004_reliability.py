"""reliability

Revision ID: 0004_reliability
Revises: 0003_platform
Create Date: 2026-12-20 04:08:40.201375

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_reliability"
down_revision: str | Sequence[str] | None = "0003_platform"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade():
    op.execute("""
    ALTER TABLE run_allocations ADD COLUMN executor text;
    ALTER TABLE users ADD COLUMN enabled boolean NOT NULL DEFAULT true;
    ALTER TABLE audit_logs ADD COLUMN details jsonb NOT NULL DEFAULT '{}';
    ALTER TABLE hosts ADD COLUMN last_disconnect text,
        ADD COLUMN last_execution timestamptz;
    ALTER TABLE worker_links ADD COLUMN protocol int, ADD COLUMN version text;
    ALTER TABLE task_runs ADD COLUMN next_check timestamptz NOT NULL DEFAULT 'epoch',
        ADD COLUMN dispatch_reason text NOT NULL DEFAULT '',
        ADD COLUMN attempt int NOT NULL DEFAULT 1;
    WITH numbered AS (
        SELECT id,row_number() over(partition by task_id order by id) n FROM task_runs
    ) UPDATE task_runs r SET attempt=n FROM numbered WHERE r.id=numbered.id;
    CREATE INDEX queue_due ON task_runs(owner_id,priority DESC,id,next_check) WHERE state='queued';
    CREATE INDEX host_active ON task_runs(host_id,agent_id) WHERE worker IS NOT NULL;
    CREATE INDEX user_active ON task_runs(owner_id) WHERE worker IS NOT NULL;

    ALTER TABLE usage_records
        ADD COLUMN epoch bigint, ADD COLUMN host_id int REFERENCES hosts,
        ADD COLUMN agent_id int REFERENCES agents, ADD COLUMN runtime text,
        ADD COLUMN pool text, ADD COLUMN pool_limit int, ADD COLUMN credential text,
        ADD COLUMN sent_at timestamptz, ADD COLUMN received_at timestamptz,
        ADD COLUMN confirmed_at timestamptz, ADD COLUMN stopped boolean NOT NULL DEFAULT false,
        ADD COLUMN state text NOT NULL DEFAULT 'legacy' CHECK (state IN
        ('legacy','reserved','sent','running','received','committed','cancelled','failed','unknown','confirmed','abandoned'));
    UPDATE usage_records u SET epoch=r.epoch,host_id=r.host_id,agent_id=r.agent_id,
        runtime=r.snapshot->'host'->>'runtime',stopped=(u.ended_at IS NOT NULL)
        FROM task_runs r WHERE u.run_id=r.id;
    -- Historical usage did not distinguish responses from network errors.
    -- Block replay of unresolved latest attempts, even after Cancel.
    WITH suspects AS (
        SELECT r.id,r.inflight FROM task_runs r
        WHERE (r.inflight>0 OR r.state='waiting')
        AND r.state<>'completed'
        AND NOT EXISTS (SELECT 1 FROM task_runs t WHERE t.task_id=r.task_id AND t.id>r.id)
    ), candidates AS (
        SELECT u.id,row_number() over (partition by run_id order by u.id desc) n,s.inflight
        FROM usage_records u JOIN suspects s ON s.id=u.run_id
    ) UPDATE usage_records u SET state='unknown', stopped=false FROM candidates c
        WHERE u.id=c.id AND c.n<=greatest(1,c.inflight);
    INSERT INTO usage_records(run_id,operation,epoch,host_id,agent_id,runtime,state)
        SELECT r.id,'legacy',r.epoch,r.host_id,r.agent_id,r.snapshot->'host'->>'runtime','unknown'
        FROM task_runs r WHERE (r.inflight>0 OR r.state='waiting') AND r.state<>'completed'
        AND NOT EXISTS (SELECT 1 FROM task_runs t WHERE t.task_id=r.task_id AND t.id>r.id)
        AND NOT EXISTS(SELECT 1 FROM usage_records u WHERE u.run_id=r.id);
    CREATE INDEX active_calls ON usage_records(host_id,pool,credential)
        WHERE NOT stopped AND state IN ('reserved','sent','running','unknown');
    CREATE INDEX unresolved_calls ON usage_records(run_id) WHERE state='unknown';
    ALTER TABLE worker_requests ADD COLUMN call_id bigint REFERENCES usage_records,
        ADD COLUMN cancelling boolean NOT NULL DEFAULT false;
    CREATE UNIQUE INDEX request_per_call ON worker_requests(call_id);
    CREATE TABLE rsi_history (
        task_id text PRIMARY KEY REFERENCES tasks(id), rounds json NOT NULL, count int NOT NULL
    );
    """)


def downgrade():
    if op.get_bind().scalar(
        sa.text("""SELECT EXISTS(SELECT FROM usage_records)
        OR EXISTS(SELECT FROM rsi_history) OR EXISTS(SELECT FROM users WHERE NOT enabled)
        OR EXISTS(SELECT FROM audit_logs) OR EXISTS(SELECT FROM worker_links)""")
    ):
        raise RuntimeError("拒绝删除调用、账号状态、审计或检查点，请恢复备份")
    op.execute("""
        ALTER TABLE run_allocations DROP COLUMN executor;
        DROP TABLE rsi_history;
        ALTER TABLE worker_requests DROP COLUMN call_id, DROP COLUMN cancelling;
        ALTER TABLE usage_records DROP COLUMN epoch, DROP COLUMN host_id, DROP COLUMN agent_id,
            DROP COLUMN runtime, DROP COLUMN pool, DROP COLUMN pool_limit, DROP COLUMN credential,
            DROP COLUMN sent_at, DROP COLUMN received_at, DROP COLUMN confirmed_at, DROP COLUMN stopped, DROP COLUMN state;
        DROP INDEX queue_due,host_active,user_active;
        ALTER TABLE task_runs DROP COLUMN next_check,DROP COLUMN dispatch_reason,DROP COLUMN attempt;
        ALTER TABLE worker_links DROP COLUMN protocol,DROP COLUMN version;
        ALTER TABLE hosts DROP COLUMN last_disconnect,DROP COLUMN last_execution;
        ALTER TABLE audit_logs DROP COLUMN details;
        ALTER TABLE users DROP COLUMN enabled;
    """)
