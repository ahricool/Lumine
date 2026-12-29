"""Retire Lumine's pre-native workbench. Downgrade restores empty tables only."""

from alembic import op

revision = "0016_retire_chats"
down_revision = "0015_directory_creation"


def upgrade():
    op.execute("""
    LOCK TABLE chat_sessions, chat_messages, chat_events, tasks, task_runs,
        usage_records, worker_requests IN SHARE ROW EXCLUSIVE MODE;

    -- Membership comes from the original FK, never a directory or Agent ID.
    CREATE TEMP TABLE retired_chats ON COMMIT DROP AS
        SELECT DISTINCT task_id, role='rsi' AS exploration FROM chat_messages;
    CREATE UNIQUE INDEX ON retired_chats(task_id);
    DO $$ BEGIN
        IF EXISTS (
            SELECT FROM chat_messages m JOIN tasks t ON t.id=m.task_id
                JOIN chat_sessions s ON s.id=m.session_id
            WHERE t.owner_id<>s.owner_id OR t.body->>'session_id' IS DISTINCT FROM s.id::text
                OR t.body->>'mode' IS DISTINCT FROM CASE WHEN m.role='rsi' THEN 'rsi' ELSE 'direct' END
        ) THEN
            RAISE EXCEPTION '旧版会话与任务归属不一致，请核对后重新迁移';
        END IF;
        IF EXISTS (
            SELECT FROM task_runs r JOIN retired_chats c USING(task_id)
            WHERE r.worker IS NOT NULL OR r.state='queued' OR r.inflight>0
                OR EXISTS (SELECT FROM usage_records u WHERE u.run_id=r.id AND u.state='unknown')
        ) THEN
            RAISE EXCEPTION '请先排空旧版会话任务并核对未确认的调用';
        END IF;
    END $$;

    DROP TABLE chat_events, chat_messages, chat_sessions;
    DROP INDEX project_writer;

    -- Retain research results but invalidate the signature: the original
    -- evaluation inputs no longer exist, so these tasks cannot be resumed.
    UPDATE tasks SET body=((body::jsonb - 'session_id' - 'session_rounds' - 'context' - 'signature')
        || '{"read_only_reason":"原始对话已清理，无法继续使用相同输入探索。"}'::jsonb)::json
        WHERE id IN (SELECT task_id FROM retired_chats WHERE exploration);
    UPDATE task_runs SET requirements=requirements-'session_id'
        WHERE task_id IN (SELECT task_id FROM retired_chats WHERE exploration);

    CREATE TEMP TABLE retired_runs ON COMMIT DROP AS
        SELECT r.id FROM task_runs r JOIN retired_chats c USING(task_id) WHERE NOT c.exploration;
    -- An old Worker mailbox can contain a copy of the conversation prompt,
    -- including the context passed to a completed exploration.
    DELETE FROM worker_requests WHERE run_id IN (
        SELECT r.id FROM task_runs r JOIN retired_chats c USING(task_id)
    );
    DELETE FROM run_allocations WHERE run_id IN (SELECT id FROM retired_runs);
    DELETE FROM run_events WHERE task_id IN (SELECT task_id FROM retired_chats WHERE NOT exploration);
    DELETE FROM artifacts WHERE run_id IN (SELECT id FROM retired_runs);
    DELETE FROM usage_records WHERE run_id IN (SELECT id FROM retired_runs);
    DELETE FROM task_runs WHERE id IN (SELECT id FROM retired_runs);
    DELETE FROM rsi_history WHERE task_id IN (SELECT task_id FROM retired_chats WHERE NOT exploration);
    DELETE FROM tasks WHERE id IN (SELECT task_id FROM retired_chats WHERE NOT exploration);
    """)


def downgrade():
    op.execute("""
    CREATE TABLE chat_sessions (
        id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner_id int NOT NULL REFERENCES users,
        host_id int NOT NULL, directory_id int NOT NULL, agent_id int NOT NULL,
        FOREIGN KEY(agent_id,host_id) REFERENCES agents(id,host_id),
        FOREIGN KEY(directory_id,host_id) REFERENCES work_directories(id,host_id),
        title text NOT NULL DEFAULT '新会话', pinned boolean NOT NULL DEFAULT false,
        archived boolean NOT NULL DEFAULT false, writable boolean NOT NULL DEFAULT false,
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX session_list ON chat_sessions(owner_id,archived,directory_id,agent_id);
    CREATE TABLE chat_messages (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        session_id int NOT NULL REFERENCES chat_sessions,
        task_id text NOT NULL REFERENCES tasks(id), role text NOT NULL CHECK(role IN ('user','assistant','rsi')),
        content text NOT NULL DEFAULT '', client_id text, request_hash text,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE(session_id,client_id), UNIQUE(task_id,role), UNIQUE(id,session_id)
    );
    CREATE UNIQUE INDEX one_reply ON chat_messages(task_id) WHERE role <> 'user';
    CREATE INDEX message_history ON chat_messages(session_id,id DESC);
    CREATE INDEX session_activity ON chat_messages(session_id,updated_at DESC);
    CREATE TABLE chat_events (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, session_id int NOT NULL,
        message_id bigint NOT NULL, run_id bigint NOT NULL REFERENCES task_runs,
        epoch bigint NOT NULL, seq int NOT NULL,
        kind text NOT NULL CHECK(kind IN ('sync','text','tool','file')), text text NOT NULL DEFAULT '',
        FOREIGN KEY(message_id,session_id) REFERENCES chat_messages(id,session_id)
    );
    CREATE INDEX chat_cursor ON chat_events(session_id,id);
    CREATE INDEX message_tools ON chat_events(message_id,id) WHERE kind IN ('tool','file');
    CREATE UNIQUE INDEX reply_sequence ON chat_events(run_id,epoch,seq) WHERE seq>0;
    CREATE INDEX project_writer ON task_runs((requirements->>'directory_id'))
        WHERE requirements->>'project_write'='true';
    """)
