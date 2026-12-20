"""Preserve delivery uncertainty across pre-lease and parallel legacy attempts."""

from alembic import op

revision = "0005_delivery"
down_revision = "0004_reliability"


def upgrade():
    # 0003 interrupted pre-lease tasks without creating a Run. A subsequent
    # cancel could overwrite the only warning. Never invent a charge or a Host.
    op.execute("""
    WITH interrupted AS (
        INSERT INTO task_runs(task_id, owner_id, state, priority, requirements,
                              reason, ended_at, inflight)
        SELECT t.id, t.owner_id,
               CASE WHEN body->>'status'='已取消' THEN 'cancelled' ELSE 'interrupted' END,
               0, '{}', '旧执行无租约，请核对外部结果后确认', now(), 1
        FROM tasks t
        WHERE NOT EXISTS (SELECT FROM task_runs r WHERE r.task_id=t.id)
          AND (body->>'status'='已中断'
               OR (body->>'status'='已取消' AND
                   (coalesce(body->>'remaining','0') <> '0'
                    OR coalesce(body->>'calls','0') <> '0')))
        RETURNING id, epoch
    )
    INSERT INTO usage_records(run_id,operation,epoch,state)
    SELECT id,'legacy',epoch,'unknown' FROM interrupted
    """)

    # In 0003 parallel calls could finish out of order. IDs describe admission
    # order only. Correct 0004's guess using open records. Where even those
    # cannot explain inflight, require review of all ambiguous legacy calls.
    op.execute("""
    WITH candidates AS (
        SELECT u.id, u.ended_at IS NULL AS unfinished,
            count(*) FILTER (WHERE u.ended_at IS NULL) OVER (PARTITION BY r.id)
                < greatest(1,r.inflight) AS ambiguous
        FROM task_runs r JOIN usage_records u ON r.id=u.run_id
        WHERE r.state<>'completed' AND (r.inflight>0 OR r.state='waiting')
          AND NOT EXISTS (SELECT FROM task_runs n WHERE n.task_id=r.task_id AND n.id>r.id)
          AND u.sent_at IS NULL AND u.received_at IS NULL
          AND u.state IN ('legacy','unknown')
          AND NOT EXISTS (SELECT FROM usage_records s WHERE s.run_id=r.id
                          AND (s.confirmed_at IS NOT NULL OR s.sent_at IS NOT NULL))
    )
    UPDATE usage_records u
    SET state=CASE WHEN c.unfinished OR c.ambiguous THEN 'unknown' ELSE 'legacy' END,
        stopped=NOT (c.unfinished OR c.ambiguous)
    FROM candidates c WHERE c.id=u.id
    """)

    # A stop requested after the last Direct checkpoint used to suppress
    # artifact creation. Only repair the latest attempt with durable proof.
    op.execute("""
    WITH finished AS (
        UPDATE task_runs r SET state='completed', reason='直接执行结果已保存',
            ended_at=coalesce(r.ended_at,now())
        FROM tasks t WHERE r.task_id=t.id AND r.inflight=0
          AND r.state IN ('paused','cancelled','timeout','interrupted','queued','failed')
          AND r.requirements->>'mode'='direct' AND t.body->>'remaining'='0'
          AND length(t.body->>'result')>0
          AND NOT EXISTS (SELECT FROM task_runs n WHERE n.task_id=r.task_id AND n.id>r.id)
          AND EXISTS (SELECT FROM usage_records u WHERE u.run_id=r.id
                      AND u.operation='direct' AND u.state='committed')
          AND NOT EXISTS (SELECT FROM usage_records u WHERE u.run_id=r.id
                          AND u.state IN ('unknown','abandoned','reserved','sent','running','received'))
        RETURNING r.id, t.body->>'result' AS content
    )
    INSERT INTO artifacts(run_id,content) SELECT id,content FROM finished
    ON CONFLICT (run_id) DO NOTHING
    """)


def downgrade():
    # All records use 0004's schema. Preserve corrections and confirmations.
    pass
