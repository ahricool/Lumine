"""Verify removal against real FKs, historical JSON references and overlapping IDs."""

import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient
from test_runner import Fake

from lumine.api import create_app
from lumine.model import Agent
from lumine.resources import seed
from lumine.store import Store
from lumine.users import hash_password


def test_upgrade_purges_only_archived_resources(empty_dsn, migration):
    command.upgrade(migration, "0017_native_models")
    with psycopg.connect(empty_dsn) as db:
        db.execute("""
        INSERT INTO hosts(config) VALUES ('{"archived":true}'), ('{"archived":false}');
        INSERT INTO agents(host_id,config) VALUES (1,'{}'),(2,'{"archived":true}'),(2,'{"archived":false}');
        UPDATE scheduler_settings SET default_agent=1;
        INSERT INTO projects(owner_id,name) VALUES(1,'x');
        INSERT INTO workspaces(project_id,name,host_id) VALUES(1,'a',1);
        INSERT INTO work_directories(host_id,path,identity,archived) VALUES
            (1,'/same','one',false),(2,'/same','one',false),(2,'/old','two',true);
        INSERT INTO directory_agents(directory_id,host_id,agent_id)
            VALUES (1,1,1),(2,2,2),(2,2,3),(3,2,3);
        INSERT INTO native_cache(directory_id,agent_id,thread,payload,refresh_at)
            SELECT directory_id,agent_id,'','{}',now() FROM directory_agents;
        INSERT INTO native_model_preferences(owner_id,directory_id,agent_id,thread,selection)
            SELECT 1,directory_id,agent_id,gen_random_uuid(),'{}' FROM directory_agents;
        INSERT INTO tasks(id,owner_id,body) VALUES
            ('host',1,'{"host_id":1}'),('agent',1,'{"agent_id":2}'),
            ('dir',1,'{"directory_id":3}'),('archived',1,'{"archived":true}'),
            ('allocation',1,'{}'),('req',1,'{}'),('usage',1,'{}'),
            ('keep',1,'{"directory_id":2,"agent_id":3,"host_id":2,"_archived_rounds":1}');
        INSERT INTO task_runs(task_id,owner_id,state,priority,requirements,ended_at) VALUES
            ('allocation',1,'completed',1,'{}',now()),('allocation',1,'failed',1,'{}',now()),
            ('req',1,'completed',1,'{"directory_id":3}',now()),('usage',1,'failed',1,'{}',now()),
            ('keep',1,'completed',1,'{}',now());
        INSERT INTO run_allocations(run_id,epoch,host_id,agent_id,snapshot) VALUES (1,1,1,1,'{}');
        INSERT INTO usage_records(run_id,operation,host_id,agent_id,state)
            VALUES (4,'direct',1,1,'unknown'),(5,'keep',2,3,'committed');
        INSERT INTO worker_deployments(host_id,username,host_key,password_ciphertext,origin,codex_path,state,target)
            VALUES(1,'test','test','test','test','test','uninstalled','test');
        INSERT INTO worker_links(host_id,session,heartbeat) VALUES (1,'w',now());
        INSERT INTO worker_requests(session,run_id,epoch,call_id) VALUES ('w',4,1,1);
        INSERT INTO run_events(task_id,owner_id,kind,message)
            VALUES ('dir',1,'created','old'),('keep',1,'created','ok');
        INSERT INTO artifacts(run_id,content) VALUES(2,'old'),(5,'ok');
        INSERT INTO rsi_history(task_id,rounds,count) VALUES ('allocation','[{}]',1),('keep','[{}]',1);
        INSERT INTO audit_logs(actor,action,target,details) VALUES
            (1,'hosts.archive',1,'{}'),(1,'agents.update',2,'{}'),(1,'native.send',1,'{}'),
            (1,'calls.confirm',NULL,'{"run_id":4}'),(1,'directories.update',3,'{}'),
            (1,'users.update',1,'{}'),(1,'directories.create',2,'{"archived":false,"agents":[2,3]}'),
            (1,'native.send',2,'{"directory_id":2,"agent_id":3}');
        """)
    with pytest.raises(Exception, match="核对未知调用"):
        command.upgrade(migration, "head")
    with psycopg.connect(empty_dsn) as db:
        assert db.execute("SELECT count(*) FROM tasks").fetchone() == (8,)
        db.execute("UPDATE usage_records SET state='confirmed' WHERE state='unknown'")
    command.upgrade(migration, "head")
    with psycopg.connect(empty_dsn) as db:
        assert db.execute("SELECT id,config FROM hosts").fetchall() == [(2, {})]
        assert db.execute("SELECT id,config FROM agents").fetchall() == [(3, {})]
        assert db.execute("SELECT id FROM work_directories").fetchall() == [(2,)]
        assert db.execute("SELECT host_id FROM workspaces").fetchall() == [(None,)]
        assert db.execute(
            "SELECT default_agent FROM scheduler_settings"
        ).fetchone() == (None,)
        for table in ("native_cache", "native_model_preferences", "directory_agents"):
            assert db.execute(
                f"SELECT directory_id,agent_id FROM {table}"
            ).fetchall() == [(2, 3)]
        for table in (
            "worker_deployments",
            "worker_links",
            "worker_requests",
            "run_allocations",
        ):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone()
        assert db.execute("SELECT id FROM tasks").fetchall() == [("keep",)]
        for table in ("task_runs", "rsi_history", "run_events"):
            assert db.execute(f"SELECT task_id FROM {table}").fetchall() == [("keep",)]
        for table in ("artifacts", "usage_records"):
            assert db.execute(f"SELECT run_id FROM {table}").fetchall() == [(5,)]
        assert db.execute(
            "SELECT details FROM audit_logs WHERE action='directories.create'"
        ).fetchone() == ({"agents": [3]},)
        assert db.execute("SELECT action FROM audit_logs ORDER BY id").fetchall() == [
            ("users.update",),
            ("directories.create",),
            ("native.send",),
        ]
    command.downgrade(migration, "0017_native_models")
    with psycopg.connect(empty_dsn) as db:
        assert db.execute("SELECT id,archived FROM work_directories").fetchall() == [
            (2, False)
        ]
    command.upgrade(migration, "head")


def test_permanent_task_and_host_deletion(dsn):
    with psycopg.connect(dsn) as db:
        email = db.execute(
            "UPDATE users SET password_hash=%s RETURNING email",
            (hash_password("test-only"),),
        ).fetchone()[0]
    with TestClient(create_app(dsn, Fake()), headers={"X-Lumine": "agent"}) as c:
        c.post(
            "/api/v1/auth/login", json={"email": email, "password": "test-only"}
        ).raise_for_status()
        with psycopg.connect(dsn) as db:
            db.execute("""
            INSERT INTO tasks(id,owner_id,body) VALUES ('first',1,'{}'),('second',1,'{"agent_id":1}'),
                    ('implicit',1,'{"signature":"default"}');
            INSERT INTO task_runs(task_id,owner_id,state,priority,requirements,ended_at)
                VALUES ('first',1,'completed',0,'{}',now());
            INSERT INTO run_events(task_id,owner_id,kind,message) VALUES('first',1,'done','done');
            INSERT INTO artifacts(run_id,content) VALUES (1,'result');
            INSERT INTO usage_records(run_id,operation,state) VALUES(1,'call','committed');
            INSERT INTO rsi_history(task_id,rounds,count) VALUES('first','[{}]',1);
            """)
        with psycopg.connect(dsn) as db:
            db.execute(
                "UPDATE task_runs SET state='queued',ended_at=NULL,next_check='infinity'"
            )
        assert c.delete("/api/tasks/first").status_code == 409
        with psycopg.connect(dsn) as db:
            assert db.execute("SELECT content FROM artifacts").fetchone() == ("result",)
            db.execute("UPDATE task_runs SET state='completed',ended_at=now()")
        assert c.delete("/api/tasks/first").is_success
        assert c.delete("/api/tasks/first").status_code == 404
        with psycopg.connect(dsn) as db:
            for table in (
                "task_runs",
                "run_events",
                "usage_records",
                "rsi_history",
                "artifacts",
            ):
                assert not db.execute(f"SELECT 1 FROM {table}").fetchone()
            assert db.execute("SELECT id FROM tasks ORDER BY id").fetchall() == [
                ("implicit",),
                ("second",),
            ]
        assert c.delete("/api/hosts/1").status_code == 409
        cfg = c.get("/api/overview").json()["hosts"][0]["config"]
        c.post("/api/hosts?key=1", json=dict(cfg, enabled=False)).raise_for_status()
        c.delete("/api/hosts/1").raise_for_status()
        assert c.delete("/api/hosts/1").status_code == 404
    with TestClient(create_app(dsn, Fake())), psycopg.connect(dsn) as db:
        for table in ("hosts", "agents", "tasks", "audit_logs"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone()


def test_default_purge_respects_explicit_run_bindings(dsn):
    with psycopg.connect(dsn) as db:
        db.execute("""
        INSERT INTO hosts(config) VALUES ('{}'), ('{}');
        INSERT INTO agents(host_id,config) VALUES (1,'{}'),(2,'{}');
        UPDATE scheduler_settings SET default_agent=1;
        INSERT INTO tasks(id,owner_id,body)
            VALUES ('bound',1,'{"signature":"model"}'),('legacy',1,'{"signature":"model"}');
        INSERT INTO task_runs(task_id,owner_id,state,priority,requirements,ended_at)
            VALUES ('bound',1,'completed',1,'{"agent_id":2}',now()),
                   ('legacy',1,'interrupted',1,'{}',now());
        INSERT INTO artifacts(run_id,content) VALUES (1,'keep');
        SELECT purge_records(host_ids => ARRAY[1]);
        """)
        assert db.execute("SELECT id FROM tasks").fetchall() == [("bound",)]
        assert db.execute("SELECT content FROM artifacts").fetchall() == [("keep",)]


def test_upgrade_retired_ssh_allows_new_api_default(empty_dsn, migration):
    command.upgrade(migration, "0017_native_models")
    with psycopg.connect(empty_dsn) as db:
        db.execute("""
        INSERT INTO hosts(config) VALUES ('{"archived":true,"transport":"ssh","reference":"ENV"}');
        INSERT INTO agents(host_id,config) VALUES (1,'{}');
        UPDATE scheduler_settings SET default_agent=1;
        """)
    command.upgrade(migration, "head")
    agent = Agent(api=("https://example.invalid", "example", "test"))
    seed(Store(empty_dsn), agent, control_center=True)
    with psycopg.connect(empty_dsn) as db:
        assert db.execute("SELECT id,config->>'transport' FROM hosts").fetchall() == [
            (2, "http")
        ]
