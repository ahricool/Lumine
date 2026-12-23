"""Resource contracts. Connection credentials only exist in the server process."""

import hashlib
import json
import os
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(min_length=1, max_length=80)]
Tags = Annotated[list[Name], Field(max_length=30)]
Strategy = Literal["load", "round", "workspace"]
Permission = Literal["text", "read", "write", "network", "command"]


class Resource(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: Name
    description: str = Field("", max_length=500)
    tags: Tags = []
    enabled: bool = True
    archived: bool = False
    capacity: int = Field(1, ge=1, le=100)
    shared: bool = False
    users: list[int] = Field([], max_length=1000)


def without_legacy_pool(config):
    return {k: v for k, v in config.items() if k not in ("pool", "pool_capacity")}


class Host(Resource):
    call_capacity: int | None = Field(None, ge=1, le=500)
    transport: Literal["ssh", "worker", "http"] = "ssh"
    runtime: Literal["api", "codex"]
    address: str = Field("", max_length=255, pattern=r"^[a-zA-Z0-9:._-]*$")
    port: int = Field(22, ge=1, le=65535)
    reference: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,31}$")
    maintenance: bool = False
    accepting: bool = True

    @model_validator(mode="before")
    @classmethod
    def accept_legacy_config(cls, data):
        # Older consoles may still submit the retired fields.
        return without_legacy_pool(data) if isinstance(data, dict) else data


class AgentSpec(Resource):
    host_id: int
    icon: str = Field("✿", max_length=12)
    role: str = Field("", max_length=100)
    prompt: str = Field("", max_length=4000)
    model: str = Field("", max_length=150, pattern=r"^[\w./:+-]*$")
    revision: str = Field("", max_length=100)
    directory: str = Field("", max_length=300, pattern=r"^(|/(?:[\w. -]+/)*[\w. -]*)$")
    seconds: int = Field(3600, ge=1, le=86400)
    calls: int = Field(200, ge=1, le=10000)
    permission: Permission = "text"
    tools: list[Name] = Field([], max_length=30)


ENGINES = {
    "codex": "Codex",
    "agy": "Antigravity (agy)",
    "claude": "Claude Code",
    "api": "Chat Completions",
}


def ensure_engines(db, host, engines):
    """Caller holds the host row lock. Keep IDs stable across CLI removal/reinstall."""
    from psycopg.types.json import Jsonb

    present = {
        r["engine"]
        for r in db.execute(
            "SELECT config->>'engine' engine FROM agents WHERE host_id=%s", (host,)
        )
    }
    for engine, label in ENGINES.items():
        if engine in engines and engine not in present:
            spec = AgentSpec(host_id=host, name=label, shared=True, capacity=100)
            db.execute(
                "INSERT INTO agents(host_id,config) VALUES(%s,%s)",
                (host, Jsonb(dict(spec.model_dump(), engine=engine))),
            )


def available_engines(health):
    # Protocol 2.1/2.2 only report the Codex version.
    if "engines" in health:
        return health["engines"]
    return {"codex": health["version"]} if health.get("version") else {}


def visible(config, user):
    return user["role"] == "admin" or config["shared"] or user["id"] in config["users"]


def private_values():
    return tuple(
        v
        for k, v in os.environ.items()
        if k.startswith(
            ("LUMINE_", "LLM_CLI_", "PGPASSWORD", "SECRET_KEY", "POSTGRES_")
        )
        and k.endswith(("PASSWORD", "_KEY", "_TOKEN", "_SECRET"))
        and len(v) >= 4
    )


def scrub(value, secrets=None):
    if secrets is None:
        secrets = private_values()
    if isinstance(value, dict):
        return {k: scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, secrets) for v in value]
    if not isinstance(value, str):
        return value
    for v in secrets:
        if v in value:
            value = value.replace(v, "[已隐藏]")
    value = re.sub(
        r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
        "[已隐藏]",
        value,
    )
    return re.sub(
        r"""(?i)(?:\b(?:bearer|(?:[\w-]*(?:api[_-]?key|password|secret|token))["']?\s*[:=])\s*["']?[^\s"',;]+|\bsk-[\w-]{8,})""",
        "[已隐藏]",
        value,
    ).replace("\x00", "")


def digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def defaults(agent):
    ssh = getattr(agent, "ssh", None)
    runtime = "codex" if agent.provider == "codex" else "api"
    limit = 2
    if ssh:
        try:
            limit = min(
                100,
                max(
                    1,
                    int(
                        os.getenv("LUMINE_DEFAULT_RUN_CAPACITY")
                        or os.getenv("LUMINE_CODEX_CONCURRENCY")
                        or 1
                    ),
                ),
            )
        except ValueError:
            limit = 1
    host = Host(
        name="默认主机",
        transport="ssh" if runtime == "codex" else "http",
        runtime=runtime,
        reference="ENV",
        shared=True,
        capacity=limit,
        address=ssh.host if ssh and re.fullmatch(r"[a-zA-Z0-9:._-]+", ssh.host) else "",
        port=int(ssh.port)
        if ssh
        and ssh.port.isdecimal()
        and len(ssh.port) <= 5
        and 0 < int(ssh.port) < 65536
        else 22,
    )
    spec = AgentSpec(
        name="Lumine",
        host_id=1,
        capacity=limit,
        shared=True,
        seconds=86400,
        calls=10000,
    )
    return host.model_dump(), spec.model_dump()


def seed(store, agent, *, control_center=False):
    from psycopg.types.json import Jsonb

    with store.connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(70701)")
        row = db.execute(
            "SELECT id,config FROM hosts WHERE config->>'reference'='ENV'"
        ).fetchone()
        if control_center and (
            agent.provider == "codex"
            or (row and row[1]["transport"] == "ssh" and not getattr(agent, "key", ""))
        ):
            # Preserve historical allocations, but never use an implicit SSH executor.
            if row:
                db.execute(
                    """UPDATE hosts SET config=config || '{"enabled":false,"archived":true}'::jsonb,
                    checked_at=NULL,health='{}' WHERE id=%s""",
                    (row[0],),
                )
                db.execute(
                    """UPDATE agents SET config=config || '{"enabled":false,"archived":true}'::jsonb
                    WHERE host_id=%s""",
                    (row[0],),
                )
            return
        if control_center and not row and not getattr(agent, "key", ""):
            return
        host, spec = defaults(agent)
        if row:
            old = row[1].copy()
            for k in ("runtime", "address", "port", "transport"):
                old[k] = host[k]
            if old != row[1]:
                db.execute(
                    "UPDATE hosts SET config=%s,health='{}',probe_after=now(),updated_at=clock_timestamp() WHERE id=%s",
                    (Jsonb(old), row[0]),
                )
            return
        spec["host_id"] = db.execute(
            "INSERT INTO hosts(config) VALUES(%s) RETURNING id", (Jsonb(host),)
        ).fetchone()[0]
        key = db.execute(
            "INSERT INTO agents(host_id,config) VALUES(%s,%s) RETURNING id",
            (spec["host_id"], Jsonb(spec)),
        ).fetchone()[0]
        db.execute("UPDATE scheduler_settings SET default_agent=%s", (key,))
