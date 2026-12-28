"""Durable project events, independent of the bounded task activity log."""

import re

from .resources import private_values, scrub
from .signals import notify


def emit(db, msg, run, kind, text="", seq=0):
    sid = msg["session_id"]
    # Commit order must agree with the SSE cursor across concurrent RSI/chat runs.
    db.execute("SELECT pg_advisory_xact_lock(70705,%s)", (sid,))
    db.execute(
        """INSERT INTO chat_events(session_id,message_id,run_id,epoch,seq,kind,text)
        VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (sid, msg["id"], run["id"], run["epoch"], seq, kind, text),
    )
    notify(db, f"chat:{sid}")


def sync_run(db, run, state):
    if not (run.get("requirements") or {}).get("session_id"):
        return
    msg = db.execute(
        """UPDATE chat_messages SET updated_at=clock_timestamp(),
        content=CASE WHEN %s THEN coalesce((SELECT content FROM artifacts WHERE run_id=%s),'')
            ELSE content END WHERE task_id=%s AND role<>'user' RETURNING id,session_id""",
        (state == "completed", run["id"], run["task_id"]),
    ).fetchone()
    if msg:
        emit(db, msg, run, "sync")


class StreamFilter:
    """Do not persist or send credentials split across WebSocket frames.

    Keep only bounded lookbehind and incomplete literal prefixes. If a
    credential starts, let the fully scrubbed final answer replace the preview.
    Missing preview frames invalidate the lookbehind on a reconnect.
    """

    def __init__(self):
        self.secrets = private_values()
        self.tail = ""
        self.pending = ""
        self.hidden = False
        self.seq = 0

    def text(self, fragment):
        if self.hidden:
            return ""
        new = self.pending + fragment.replace("\x00", "")
        window = self.tail + new
        if scrub(window, self.secrets) != window or re.search(
            r"(?i)\bsk-|-----BEGIN |(?:api[_-]?key|password|secret|token)[\"']?\s*[:=]|\bbearer\s",
            window,
        ):
            self.hidden = True
            self.pending = self.tail = ""
            return "[已隐藏]"
        # Hold possible prefixes until the next token resolves them.
        length = 0
        for value in self.secrets:
            for i in range(min(len(value) - 1, len(new)), length, -1):
                if new.endswith(value[:i]):
                    length = i
                    break
        cut = len(new) - length
        self.pending = new[cut:]
        self.tail = (self.tail + new[:cut])[-128:]
        return new[:cut]


def delta(db, request, data, streams):
    if (
        request["state"] != "running"
        or data.get("kind") not in ("text", "tool", "file")
        or not isinstance(data.get("text"), str)
        or not 0 < len(data["text"]) <= 65536
        or type(data.get("seq")) is not int
        or not 0 < data["seq"] < 2**31
    ):
        return
    msg = db.execute(
        """SELECT m.id,m.session_id FROM chat_messages m
        JOIN task_runs r ON m.task_id=r.task_id AND m.role='assistant'
        JOIN usage_records u ON u.run_id=r.id AND u.epoch=r.epoch
        WHERE r.id=%s AND r.epoch=%s AND u.id=%s AND u.operation='direct'
        AND u.state IN ('sent','running') AND NOT u.stopped""",
        (data["run_id"], data["epoch"], data["call_id"]),
    ).fetchone()
    if msg:
        stream = streams[request["id"]]
        if data["seq"] <= stream.seq:
            return
        if data["seq"] != stream.seq + 1:
            stream.hidden = True
        stream.seq = data["seq"]
        emit(
            db,
            msg,
            {"id": data["run_id"], "epoch": data["epoch"]},
            data["kind"],
            stream.text(data["text"])
            if data["kind"] == "text"
            else scrub(data["text"]),
            data["seq"],
        )
