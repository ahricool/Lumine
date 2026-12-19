"""Separate admission, durable execution and event history from RSI checkpoints."""

import sqlalchemy as sa
from alembic import op

revision = "0003_platform"
down_revision = "0002_users"


def upgrade():
    op.execute("""
    ALTER TABLE users ADD COLUMN quota int NOT NULL DEFAULT 2 CHECK(quota>=0),
        ADD COLUMN dispatched timestamptz;
    UPDATE users SET quota=16 WHERE role='admin';
    ALTER TABLE tasks ADD COLUMN created_at timestamptz DEFAULT now(),
        ADD COLUMN binding text;
    UPDATE tasks SET body=jsonb_set(jsonb_set(body::jsonb,'{status}','"已中断"'),
        '{stage}','"旧执行无租约，请确认后继续"')::json
        WHERE body->>'status' IN ('运行中','排队中');
    CREATE TABLE scheduler_settings (
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        capacity int NOT NULL DEFAULT 16 CHECK(capacity>0),
        strategy text NOT NULL DEFAULT 'load',
        cursor_id int NOT NULL DEFAULT 0
    );
    INSERT INTO scheduler_settings DEFAULT VALUES;
    CREATE TABLE hosts (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        config jsonb NOT NULL,
        health jsonb NOT NULL DEFAULT '{}',
        checked_at timestamptz, last_success timestamptz,
        probe_after timestamptz NOT NULL DEFAULT now(),
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE agents (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        host_id int NOT NULL REFERENCES hosts,
        config jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    ALTER TABLE scheduler_settings ADD COLUMN default_agent integer REFERENCES agents;
    CREATE INDEX agent_host ON agents(host_id);
    CREATE TABLE projects (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        owner_id int NOT NULL REFERENCES users,
        name text NOT NULL, UNIQUE(owner_id,name)
    );
    CREATE TABLE workspaces (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        project_id int NOT NULL REFERENCES projects,
        name text NOT NULL, host_id int REFERENCES hosts,
        UNIQUE(project_id,name)
    );
    CREATE TABLE task_runs (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        task_id text NOT NULL REFERENCES tasks(id),
        owner_id int NOT NULL REFERENCES users,
        state text NOT NULL CHECK(state IN ('queued','assigned','starting','running',
            'pausing','paused','waiting','cancelling','cancelled','completed',
            'failed','timeout','interrupted')),
        priority int NOT NULL,
        requirements jsonb NOT NULL,
        reason text NOT NULL DEFAULT '',
        host_id int REFERENCES hosts, agent_id int REFERENCES agents,
        snapshot jsonb, actual_model text,
        created_at timestamptz NOT NULL DEFAULT now(),
        started_at timestamptz, ended_at timestamptz, deadline timestamptz,
        worker text, epoch bigint NOT NULL DEFAULT 0, expires timestamptz,
        calls int NOT NULL DEFAULT 0, inflight int NOT NULL DEFAULT 0,
        CHECK((worker IS NOT NULL) = (expires IS NOT NULL)),
        CHECK((worker IS NOT NULL) = (state IN
            ('assigned','starting','running','pausing','cancelling')))
    );
    CREATE UNIQUE INDEX one_open_run ON task_runs(task_id)
        WHERE ended_at IS NULL;
    CREATE INDEX queue ON task_runs(priority DESC,id) WHERE state='queued';
    CREATE INDEX leases ON task_runs(expires) WHERE worker IS NOT NULL;
    CREATE INDEX task_history ON task_runs(task_id,id DESC);
    CREATE INDEX user_history ON task_runs(owner_id,id DESC);
    CREATE INDEX agent_history ON task_runs(agent_id,id DESC);
    CREATE INDEX host_history ON task_runs(host_id,id DESC);
    CREATE TABLE run_allocations (
        run_id bigint NOT NULL REFERENCES task_runs,
        epoch bigint NOT NULL,
        host_id int NOT NULL REFERENCES hosts,
        agent_id int NOT NULL REFERENCES agents,
        snapshot jsonb NOT NULL,
        at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(run_id,epoch)
    );
    CREATE TABLE run_events (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        task_id text NOT NULL REFERENCES tasks(id), run_id bigint REFERENCES task_runs,
        owner_id int NOT NULL REFERENCES users, kind text NOT NULL, message text NOT NULL,
        at timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX task_events ON run_events(task_id,id);
    CREATE INDEX user_events ON run_events(owner_id,id);
    CREATE TABLE artifacts (
        run_id bigint PRIMARY KEY REFERENCES task_runs, kind text NOT NULL DEFAULT 'text',
        content text NOT NULL
    );
    CREATE TABLE usage_records (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, run_id bigint NOT NULL REFERENCES task_runs,
        operation text NOT NULL, model text, tokens bigint, cost_usd numeric,
        started_at timestamptz NOT NULL DEFAULT clock_timestamp(), ended_at timestamptz
    );
    CREATE INDEX run_usage ON usage_records(run_id);
    CREATE TABLE worker_links (
        host_id int PRIMARY KEY REFERENCES hosts,
        session text UNIQUE NOT NULL, heartbeat timestamptz NOT NULL, refresh boolean NOT NULL DEFAULT false
    );
    CREATE TABLE worker_requests (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        session text NOT NULL REFERENCES worker_links(session) ON DELETE CASCADE,
        run_id bigint NOT NULL REFERENCES task_runs, epoch bigint NOT NULL,
        payload jsonb, sent boolean NOT NULL DEFAULT false, response jsonb,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX worker_pending ON worker_requests(session,id);
    CREATE TABLE audit_logs (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        actor int NOT NULL REFERENCES users, action text NOT NULL, target int,
        at timestamptz DEFAULT now()
    )
    """)


def downgrade():
    op.execute(
        "LOCK TABLE task_runs,hosts,projects,audit_logs,run_events IN ACCESS EXCLUSIVE MODE"
    )
    if op.get_bind().scalar(
        sa.text("""SELECT EXISTS(SELECT FROM task_runs)
        OR EXISTS(SELECT FROM hosts) OR EXISTS(SELECT FROM projects)
        OR EXISTS(SELECT FROM audit_logs) OR EXISTS(SELECT FROM run_events)""")
    ):
        raise RuntimeError("已有平台数据，拒绝删除执行和授权记录。")
    op.execute("""
        DROP TABLE worker_requests,worker_links,usage_records,artifacts,run_allocations,run_events,task_runs,workspaces,projects,
            agents,hosts,audit_logs,scheduler_settings;
        ALTER TABLE tasks DROP COLUMN binding, DROP COLUMN created_at;
        ALTER TABLE users DROP COLUMN quota, DROP COLUMN dispatched
    """)
