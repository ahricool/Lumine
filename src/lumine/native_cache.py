"""A binding has one index (empty thread) and one recent page per opened thread.

The Worker owns history. Refresh claims span replicas, but never keep a database
transaction open while the Worker is reading the CLI's files.
"""

from uuid import uuid4

from psycopg.types.json import Jsonb


def key(body):
    return body.directory_id, body.agent_id, str(getattr(body, "thread", ""))


def snapshot(db, body, known):
    return db.execute(
        """SELECT version, CASE WHEN version IS DISTINCT FROM %s THEN payload END AS payload,
                  refresh_at <= now() AS due
           FROM native_cache WHERE directory_id=%s AND agent_id=%s AND thread=%s""",
        (known, *key(body)),
    ).fetchone()


def claim(db, body, force):
    row = db.execute(
        """INSERT INTO native_cache AS c(directory_id,agent_id,thread,refresh_at)
           VALUES (%s,%s,%s,now()+interval '40 seconds')
           ON CONFLICT (directory_id,agent_id,thread) DO UPDATE
           SET generation=DEFAULT, refresh_at=excluded.refresh_at
           WHERE %s OR c.refresh_at <= now()
           RETURNING generation, payload->'session'->>'revision' AS revision""",
        (*key(body), force),
    ).fetchone()
    return (row["generation"], row["revision"]) if row else None


def publish(db, body, token, data):
    # A revision match only confirms the text. Busy flags, titles and running
    # state can change independently of transcript writes.
    entry = key(body)
    row = db.execute(
        """SELECT payload FROM native_cache
           WHERE directory_id=%s AND agent_id=%s AND thread=%s AND generation=%s FOR UPDATE""",
        (*entry, token),
    ).fetchone()
    if not row:
        return
    old = row["payload"]
    if data.get("unchanged") and old and "messages" in old:
        data = {**old, "session": data["session"], "busy": data["busy"]}
    if old != data:
        db.execute(
            """UPDATE native_cache SET payload=%s, version=%s
               WHERE directory_id=%s AND agent_id=%s AND thread=%s""",
            (Jsonb(data), uuid4(), *entry),
        )
    if not entry[2]:
        # A direct URL may have populated a page before it ever appeared in
        # the list. Prune even on identical lists, but spare newer reads.
        db.execute(
            """DELETE FROM native_cache WHERE directory_id=%s AND agent_id=%s
               AND thread<>'' AND generation < %s AND NOT (thread=ANY(%s::text[]))""",
            (*entry[:2], token, [s["thread"] for s in data["sessions"]]),
        )
    db.execute(
        """UPDATE native_cache SET refresh_at=now()+interval '2 seconds'
           WHERE directory_id=%s AND agent_id=%s AND thread=%s""",
        entry,
    )


def release(db, body, token, missing):
    db.execute(
        """DELETE FROM native_cache WHERE directory_id=%s AND agent_id=%s AND thread=%s
           AND generation=%s AND (payload IS NULL OR %s)""",
        (*key(body), token, missing),
    )
    db.execute(
        """UPDATE native_cache SET refresh_at=now()+interval '2 seconds'
           WHERE directory_id=%s AND agent_id=%s AND thread=%s AND generation=%s""",
        (*key(body), token),
    )


def invalidate(db, body, thread):
    db.execute(
        """UPDATE native_cache SET generation=DEFAULT,refresh_at=now()
           WHERE directory_id=%s AND agent_id=%s AND thread IN ('',%s)""",
        (body.directory_id, body.agent_id, str(thread or "")),
    )
