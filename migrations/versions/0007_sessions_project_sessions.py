"""Project directories, user-owned conversations and resumable streams."""

from alembic import op

revision = "0007_sessions"
down_revision = "0006_workers"


def upgrade():
    op.execute("""
    CREATE TABLE work_directories (
        id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        host_id int NOT NULL REFERENCES hosts, path text NOT NULL, identity text NOT NULL,
        alias text NOT NULL DEFAULT '', users int[] NOT NULL DEFAULT '{}',
        shared boolean NOT NULL DEFAULT false, writable boolean NOT NULL DEFAULT false,
        archived boolean NOT NULL DEFAULT false, error text NOT NULL DEFAULT '',
        UNIQUE(host_id,path), UNIQUE(host_id,identity), UNIQUE(id,host_id)
    );
    ALTER TABLE agents ADD CONSTRAINT agent_on_host UNIQUE(id,host_id);
    CREATE TABLE directory_agents (
        directory_id int NOT NULL, host_id int NOT NULL, agent_id int NOT NULL,
        PRIMARY KEY(directory_id,agent_id),
        FOREIGN KEY(directory_id,host_id) REFERENCES work_directories(id,host_id),
        FOREIGN KEY(agent_id,host_id) REFERENCES agents(id,host_id)
    );
    CREATE INDEX directory_agent ON directory_agents(agent_id);
    CREATE TABLE directory_checks (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        session text NOT NULL REFERENCES worker_links(session) ON DELETE CASCADE,
        path text NOT NULL, writable boolean NOT NULL, sent boolean NOT NULL DEFAULT false,
        result jsonb, created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX pending_directory_checks ON directory_checks(session) WHERE NOT sent;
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


def downgrade():
    op.execute("""
    LOCK TABLE work_directories IN ACCESS EXCLUSIVE MODE;
    DO $$ BEGIN
        IF EXISTS(SELECT FROM work_directories) THEN
            RAISE EXCEPTION '拒绝删除已登记目录和会话';
        END IF;
    END $$;
    DROP TABLE chat_events,chat_messages,chat_sessions,directory_checks,directory_agents,work_directories;
    DROP INDEX project_writer;
    ALTER TABLE agents DROP CONSTRAINT agent_on_host;
    """)
