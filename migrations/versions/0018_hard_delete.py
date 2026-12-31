"""Remove archives. The upgrade and the DELETE endpoints share the same purge."""

from alembic import op

revision = "0018_hard_delete"
down_revision = "0017_native_models"


def upgrade():
    op.execute("""
    SELECT pg_advisory_xact_lock(70701);
    LOCK TABLE hosts, agents, work_directories, tasks, task_runs, native_permits,
        worker_deployments, usage_records IN SHARE ROW EXCLUSIVE MODE;

    ALTER TABLE scheduler_settings ADD COLUMN seed_default boolean NOT NULL DEFAULT true;

    -- Caller holds the admission lock. Include unscheduled requests, prior
    -- allocations and every attempt of a matching task, even after reassignment.
    CREATE FUNCTION purge_records(
        host_ids int[] DEFAULT '{}', agent_ids int[] DEFAULT '{}',
        directory_ids int[] DEFAULT '{}', task_ids text[] DEFAULT '{}'
    ) RETURNS int[] LANGUAGE plpgsql AS $$
    DECLARE
        run_ids bigint[];
    BEGIN
        agent_ids := ARRAY(SELECT id FROM agents WHERE host_id=ANY(host_ids) OR id=ANY(agent_ids));
        directory_ids := ARRAY(SELECT id FROM work_directories
            WHERE host_id=ANY(host_ids) OR id=ANY(directory_ids));

        IF EXISTS (SELECT FROM worker_deployments WHERE host_id=ANY(host_ids)
            AND state IN ('queued','deploying','connecting','uninstall_queued','uninstalling')) THEN
            RAISE EXCEPTION '请等待 Worker 部署或卸载结束';
        END IF;
        IF EXISTS (SELECT FROM native_permits WHERE host_id=ANY(host_ids)
            OR directory_id=ANY(directory_ids) OR agent_id=ANY(agent_ids)) THEN
            RAISE EXCEPTION '请先结束原生会话调用并核对未知结果';
        END IF;

        IF cardinality(host_ids)+cardinality(agent_ids)+cardinality(directory_ids)>0 THEN
            task_ids := ARRAY(
                SELECT unnest(task_ids)
                UNION SELECT id FROM tasks WHERE body->>'host_id'=ANY(host_ids::text[])
                    OR body->>'agent_id'=ANY(agent_ids::text[])
                    OR body->>'directory_id'=ANY(directory_ids::text[])
                -- Fall back to ENV only without explicit binding evidence.
                -- 0005 may have added a synthetic Run with no resources.
                UNION SELECT t.id FROM tasks t WHERE body->>'strategy' IS NULL
                    AND body->>'signature' IS NOT NULL AND body->>'agent_id' IS NULL
                    AND body->>'host_id' IS NULL AND body->>'directory_id' IS NULL
                    AND NOT EXISTS (
                        SELECT FROM task_runs r WHERE r.task_id=t.id AND (
                            r.host_id IS NOT NULL OR r.agent_id IS NOT NULL
                            OR r.requirements->>'host_id' IS NOT NULL
                            OR r.requirements->>'agent_id' IS NOT NULL
                            OR r.requirements->>'directory_id' IS NOT NULL
                            OR EXISTS (SELECT FROM run_allocations WHERE run_id=r.id)
                            OR EXISTS (SELECT FROM usage_records WHERE run_id=r.id
                                AND (host_id IS NOT NULL OR agent_id IS NOT NULL))
                        )
                    )
                    AND EXISTS (SELECT FROM scheduler_settings WHERE default_agent=ANY(agent_ids))
                UNION SELECT task_id FROM task_runs WHERE host_id=ANY(host_ids) OR agent_id=ANY(agent_ids)
                    OR requirements->>'host_id'=ANY(host_ids::text[])
                    OR requirements->>'agent_id'=ANY(agent_ids::text[])
                    OR requirements->>'directory_id'=ANY(directory_ids::text[])
                UNION SELECT task_id FROM task_runs WHERE id IN (
                    SELECT run_id FROM run_allocations WHERE host_id=ANY(host_ids) OR agent_id=ANY(agent_ids)
                    UNION ALL SELECT run_id FROM usage_records WHERE host_id=ANY(host_ids) OR agent_id=ANY(agent_ids)
                )
            );
        END IF;

        run_ids := ARRAY(SELECT id FROM task_runs WHERE task_id=ANY(task_ids));
        IF EXISTS (SELECT FROM task_runs WHERE id=ANY(run_ids)
            AND (worker IS NOT NULL OR state='queued' OR inflight>0))
            OR EXISTS (SELECT FROM usage_records WHERE run_id=ANY(run_ids)
                AND state IN ('reserved','sent','running','unknown')) THEN
            RAISE EXCEPTION '请先停止排队或运行中的任务，并核对未知调用';
        END IF;

        DELETE FROM audit_logs WHERE
            (action LIKE 'calls.%' AND details->>'run_id'=ANY(run_ids::text[]))
            OR (action LIKE 'directories.%' AND target=ANY(directory_ids))
            OR (action LIKE 'agents.%' AND target=ANY(agent_ids))
            OR (action LIKE 'hosts.%' AND target=ANY(host_ids))
            OR (action LIKE 'native.%' AND (target=ANY(host_ids)
                OR details->>'directory_id'=ANY(directory_ids::text[])
                OR details->>'agent_id'=ANY(agent_ids::text[])));
        -- A surviving directory may have shared an archived Agent.
        IF cardinality(agent_ids)>0 THEN
            UPDATE audit_logs SET details=jsonb_set(details, '{agents}', (
                SELECT coalesce(jsonb_agg(item ORDER BY ord), '[]'::jsonb)
                FROM jsonb_array_elements(details->'agents') WITH ORDINALITY AS ids(item,ord)
                WHERE item::text <> ALL(agent_ids::text[])
            )) WHERE action LIKE 'directories.%' AND jsonb_typeof(details->'agents')='array'
                AND EXISTS (SELECT FROM unnest(agent_ids) a(id) WHERE details->'agents' @> to_jsonb(a.id));
        END IF;
        DELETE FROM worker_requests WHERE run_id=ANY(run_ids);
        DELETE FROM run_allocations WHERE run_id=ANY(run_ids);
        DELETE FROM run_events WHERE task_id=ANY(task_ids) OR run_id=ANY(run_ids);
        DELETE FROM artifacts WHERE run_id=ANY(run_ids);
        DELETE FROM usage_records WHERE run_id=ANY(run_ids);
        DELETE FROM task_runs WHERE id=ANY(run_ids);
        DELETE FROM rsi_history WHERE task_id=ANY(task_ids);
        DELETE FROM tasks WHERE id=ANY(task_ids);

        -- Both native_cache and native_model_preferences cascade from bindings.
        DELETE FROM directory_agents WHERE directory_id=ANY(directory_ids) OR agent_id=ANY(agent_ids);
        DELETE FROM directory_checks c USING worker_links l, work_directories d
            WHERE c.session=l.session AND l.host_id=d.host_id AND d.id=ANY(directory_ids)
                AND (c.path=d.path OR c.result->>'path'=d.path);
        DELETE FROM work_directories WHERE id=ANY(directory_ids);
        UPDATE workspaces SET host_id=NULL WHERE host_id=ANY(host_ids);
        -- The control center retired implicit SSH automatically. Removing
        -- it must not prevent first-time setup of a different HTTP provider.
        UPDATE scheduler_settings SET default_agent=NULL,seed_default=EXISTS (
            SELECT FROM agents a JOIN hosts h ON h.id=a.host_id
            WHERE a.id=default_agent AND h.config->>'reference'='ENV'
                AND h.config->>'transport'='ssh'
        ) WHERE default_agent=ANY(agent_ids);
        DELETE FROM agents WHERE id=ANY(agent_ids);
        DELETE FROM worker_links WHERE host_id=ANY(host_ids);
        DELETE FROM worker_deployments WHERE host_id=ANY(host_ids);
        DELETE FROM hosts WHERE id=ANY(host_ids);
        RETURN directory_ids;
    END $$;

    SELECT purge_records(
        ARRAY(SELECT id FROM hosts WHERE config->>'archived'='true'),
        ARRAY(SELECT id FROM agents WHERE config->>'archived'='true'),
        ARRAY(SELECT id FROM work_directories WHERE archived),
        ARRAY(SELECT id FROM tasks WHERE body->>'archived'='true')
    );
    ALTER TABLE work_directories DROP COLUMN archived;
    UPDATE hosts SET config=config-'archived' WHERE config ? 'archived';
    UPDATE agents SET config=config-'archived' WHERE config ? 'archived';
    UPDATE task_runs SET snapshot=snapshot #- '{host,archived}' #- '{agent,archived}'
        WHERE snapshot->'host' ? 'archived' OR snapshot->'agent' ? 'archived';
    UPDATE run_allocations SET snapshot=snapshot #- '{host,archived}' #- '{agent,archived}'
        WHERE snapshot->'host' ? 'archived' OR snapshot->'agent' ? 'archived';
    UPDATE audit_logs SET details=details-'archived' #- '{before,archived}' #- '{after,archived}'
        WHERE action LIKE 'directories.%' OR action LIKE 'hosts.%' OR action LIKE 'agents.%';
    """)


def downgrade():
    # Only restore the old contract. Deleted rows cannot be reconstructed.
    op.execute("""
    DROP FUNCTION purge_records(int[],int[],int[],text[]);
    ALTER TABLE scheduler_settings DROP COLUMN seed_default;
    ALTER TABLE work_directories ADD COLUMN archived boolean NOT NULL DEFAULT false;
    UPDATE hosts SET config=config || '{"archived": false}'::jsonb;
    UPDATE agents SET config=config || '{"archived": false}'::jsonb;
    """)
