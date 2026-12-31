import asyncio

import asyncssh
import httpx
import pytest

from lumine.api import create_app
from lumine.store import Store


def test_no_implicit_ssh_host(dsn, monkeypatch):
    monkeypatch.setenv("LUMINE_PROVIDER", "codex")

    async def check():
        app = create_app(dsn)
        async with app.router.lifespan_context(app):
            with Store(dsn).connect() as db:
                assert not db.execute("SELECT id FROM hosts").fetchall()

    asyncio.run(check())


def test_deploy_from_console(dsn, sign_in, monkeypatch):
    from lumine import provision
    from lumine.bridge import Link
    from lumine.users import hash_password

    # Drive the two schedulers explicitly, without contacting a real SSH server.
    monkeypatch.setattr(provision.Provisioner, "start", lambda self: None)
    monkeypatch.setenv("SECRET_KEY", "x" * 64)
    monkeypatch.setenv("LUMINE_PROVIDER", "codex")
    monkeypatch.setattr(provision, "REVISION", "a" * 40)
    password = "  test-only-long-password  "
    key = asyncssh.generate_private_key("ssh-ed25519")

    async def check():
        app = create_app(dsn)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Lumine": "agent"},
            ) as c,
        ):
            await sign_in(c)
            cfg = {
                "name": "primary",
                "shared": True,
                "runtime": "codex",
                "transport": "worker",
                "address": "127.0.0.1",
                "deployment": {
                    "username": "root",
                    "password": password,
                    "host_key": key.export_public_key().decode(),
                    "origin": "ws://localhost:8310",
                },
            }
            settings = cfg["deployment"]
            for field, value in (
                ("password", ""),
                ("host_key", "invalid"),
                ("origin", "ws://other"),
                ("origin", "wss://user:secret@other"),
            ):
                bad = await c.post(
                    "/api/hosts", json={**cfg, "deployment": {**settings, field: value}}
                )
                assert bad.status_code == 409 and password.strip() not in bad.text
            r = await c.post("/api/hosts", json=cfg)
            assert r.is_success, r.text
            assert password.strip() not in r.text
            host = r.json()["id"]
            store = app.state.store
            endpoint = f"/api/hosts/{host}/deploy"
            with store.session() as db:
                row = db.execute("SELECT * FROM worker_deployments").fetchone()
                assert (
                    row["username"] == "root"
                    and password.strip().encode() not in row["password_ciphertext"]
                )
                for table in ("hosts", "audit_logs"):
                    assert password.strip() not in str(
                        db.execute(f"SELECT * FROM {table}").fetchall()
                    )
            assert password.strip() not in (await c.get("/api/overview")).text
            a, b = await asyncio.gather(
                *(asyncio.to_thread(provision.claim, store) for _ in range(2))
            )
            assert bool(a) != bool(b)
            first = a or b
            auth = "Bearer " + first["token"]
            assert not Link(store, host).attach(auth, 2, "2.0.0", "b" * 40)
            provision.finish(store, first, None)
            with store.session() as db:
                db.execute(
                    "UPDATE worker_deployments SET updated_at=now()-interval '2 minutes'"
                )
            assert not provision.claim(store)
            h = (await c.get("/api/overview")).json()["hosts"][0]
            assert h["deployment"]["state"] == "failed"
            update = f"/api/hosts?key={host}"
            for enabled in (True, False):
                direct = {**h["config"], "archived": True, "enabled": enabled}
                assert (await c.post(update, json=direct)).status_code == 422
            assert (await c.delete(f"/api/hosts/{host}")).status_code == 409
            assert (
                await c.post(update, json=dict(h["config"], enabled=False))
            ).status_code == 409
            assert (await c.post(endpoint, json={"target": "a" * 40})).is_success
            assert not Link(store, host).attach(auth, 2, "2.0.0", "a" * 40)
            monkeypatch.setattr(provision, "REVISION", "b" * 40)
            assert not provision.claim(store)
            assert (await c.get("/api/overview")).json()["hosts"][0]["deployment"][
                "state"
            ] == "failed"
            assert (await c.post(endpoint, json={"target": "b" * 40})).is_success
            second = provision.claim(store)
            provision.finish(store, first, "late error")
            link = Link(store, host)
            assert link.attach("Bearer " + second["token"], 2, "2.0.0", "b" * 40)
            link.accept({"type": "health", "data": {"version": "test"}})
            provision.finish(store, second, None)
            assert (await c.get("/api/overview")).json()["hosts"][0]["deployment"][
                "state"
            ] == "ready"
            disable = f"/api/hosts/{host}/disable"
            stamp = {"updated_at": h["deployment"]["updated_at"]}
            assert (await c.post(disable, json=stamp)).status_code == 409
            h = (await c.get("/api/overview")).json()["hosts"][0]
            stamp = {"updated_at": h["deployment"]["updated_at"]}
            assert (await c.post(disable, json=stamp)).status_code == 202
            assert (await c.post(disable, json=stamp)).status_code == 409
            assert not link.attach("Bearer " + second["token"], 2, "2.0.0", "b" * 40)
            removal = provision.claim(store)
            assert removal["state"] == "uninstall_queued"
            assert not provision.claim(store)
            delete = f"/api/hosts/{host}"
            assert (await c.delete(delete)).status_code == 409
            provision.finish(store, removal, "SSH 连接失败")
            assert (await c.delete(delete)).status_code == 409
            h = (await c.get("/api/overview")).json()["hosts"][0]
            assert h["deployment"]["state"] == "uninstall_failed"
            retry = {"updated_at": h["deployment"]["updated_at"]}
            assert (await c.post(disable, json=retry)).status_code == 202
            current = provision.claim(store)
            provision.finish(store, removal, None)
            assert (await c.delete(delete)).status_code == 409
            provision.finish(store, current, None)
            with store.session() as db:
                row = db.execute("SELECT * FROM worker_deployments").fetchone()
                assert row["state"] == "uninstalled"
                assert not any(
                    row[k] for k in ("token_hash", "pending_hash", "installed")
                )
                db.execute(
                    "INSERT INTO users(username,email,role,password_hash) VALUES('guest','guest@local','user',%s)",
                    (hash_password("test-only"),),
                )
            await c.post("/api/v1/auth/logout")
            assert (
                await c.post(
                    "/api/v1/auth/login",
                    json={"email": "guest@local", "password": "test-only"},
                )
            ).is_success
            assert (await c.delete(delete)).status_code == 403
            assert (await c.post(disable, json=stamp)).status_code == 403
            public = await c.get("/api/overview")
            assert public.json()["hosts"][0]["deployment"] is None
            assert (
                "host_key" not in public.text
                and "password_ciphertext" not in public.text
            )
            assert (
                await c.post(endpoint, json={"target": "b" * 40})
            ).status_code == 403
            assert (
                await c.post("/api/hosts/ssh-key", json={"address": "localhost"})
            ).status_code == 403

    asyncio.run(check())


@pytest.mark.parametrize("migrate", [False, True])
def test_ssh_to_worker_and_explicit_upgrade(
    dsn, sign_in, tmp_path, monkeypatch, migrate
):
    import fcntl
    import json
    import os
    import shutil
    import signal
    import subprocess
    import sys
    from pathlib import Path

    import uvicorn
    from lab import port
    from test_platform import fake_cli, submit, until

    from lumine import provision

    repo = tmp_path / "source"
    home = tmp_path / "home"
    home.mkdir()
    cli = home / "codex"
    fake_cli(cli)
    for name in [
        ".gitignore",
        "src/lumine/worker.py",
        "src/lumine/project_codex.py",
        "src/lumine/cli_turn.py",
        "src/lumine/native_cli.py",
        "src/lumine/native_turn.py",
        "src/lumine/model_options.py",
        "src/lumine/slash.py",
        "src/lumine/project_tools.py",
        "src/lumine/probe.py",
        "src/lumine/codex_host.py",
        "scripts/worker.sh",
        "scripts/launch_worker.py",
    ]:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(name, repo / name)

    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@local",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=repo,
            text=True,
        ).strip()

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "initial")
    first = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "upgrade")
    second = git("rev-parse", "HEAD")
    monkeypatch.setattr(provision, "REPOSITORY", repo.as_uri())
    monkeypatch.setattr(provision, "REVISION", first)
    monkeypatch.setenv("LUMINE_PROVIDER", "codex")
    monkeypatch.setenv("LUMINE_DEPLOY_KEY", "y" * 64)
    key = asyncssh.generate_private_key("ssh-ed25519")
    calls = []
    password = "  special $' pass  "

    class Device(asyncssh.SSHServer):
        def password_auth_supported(self):
            return True

        def validate_password(self, username, value):
            return username == "root" and value == password

    # Use the installed wheel contents so even fresh CI caches work offline.
    from importlib.metadata import distribution
    from zipfile import ZipFile

    dist = distribution("websockets")
    tag = dist.read_text("WHEEL").split("Tag: ")[1].splitlines()[0]
    with ZipFile(tmp_path / f"websockets-{dist.version}-{tag}.whl", "w") as wheel:
        for entry in dist.files:
            if entry.parts[0].startswith("websockets") and entry.suffix != ".pyc":
                wheel.write(dist.locate_file(entry), str(entry))

    env = {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "UV_OFFLINE": "1",
        "UV_FIND_LINKS": str(tmp_path),
        "UV_NO_INDEX": "1",
        "UV_CACHE_DIR": subprocess.check_output(
            ["uv", "cache", "dir"], text=True
        ).strip(),
        "UV_PYTHON_INSTALL_DIR": subprocess.check_output(
            ["uv", "python", "dir"], text=True
        ).strip(),
    }

    legacy = None

    async def remote(channel):
        nonlocal legacy
        assert password.strip() not in channel.command
        calls.append(channel.command)
        incoming = await channel.stdin.read()
        if migrate and len(calls) == 1:
            # Model the previous layout, including the inherited lifetime lock.
            old = home / "svr" / ("Lumine-worker-" + incoming.splitlines()[0])
            await asyncio.to_thread(
                subprocess.run, ["git", "clone", "-q", repo.as_uri(), old], check=True
            )
            (old / "sentinel").write_text("keep")
            script = old / ".worker-releases" / second / "worker.py"
            script.parent.mkdir(parents=True)
            script.write_text("import time; time.sleep(90)")
            with (old / ".worker.pid").open("w") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                legacy = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-I",
                    script,
                    "--managed",
                    pass_fds=(f.fileno(),),
                )
                f.write(str(legacy.pid))
        proc = await asyncio.create_subprocess_shell(
            channel.command, env=env, cwd=home, stdin=asyncio.subprocess.PIPE
        )
        await proc.communicate(incoming.encode())
        channel.exit(proc.returncode)

    async def check():
        addr = port()
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(dsn), host="127.0.0.1", port=addr, log_level="warning"
            )
        )
        task = asyncio.create_task(server.serve())
        try:
            async with asyncio.timeout(8):
                while not server.started:
                    await asyncio.sleep(0.05)
            async with (
                await asyncssh.listen(
                    "127.0.0.1",
                    0,
                    server_factory=Device,
                    server_host_keys=[key],
                    process_factory=remote,
                ) as listener,
                httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{addr}",
                    headers={"X-Lumine": "agent"},
                    trust_env=False,
                ) as c,
            ):
                await sign_in(c)
                address = {"address": "127.0.0.1", "port": listener.get_port()}
                result = await c.post("/api/hosts/ssh-key", json=address)
                assert result.json()["fingerprint"] == key.get_fingerprint()
                settings = {
                    "username": "root",
                    "host_key": result.json()["host_key"],
                    "origin": f"ws://127.0.0.1:{addr}",
                    "codex_path": str(cli),
                }
                cfg = {
                    "name": "primary",
                    "runtime": "codex",
                    "transport": "worker",
                    **address,
                    "deployment": {**settings, "password": password},
                }
                result = await c.post("/api/hosts", json=cfg)
                assert result.is_success, result.text
                host = result.json()["id"]
                endpoint = f"/api/hosts/{host}/deploy"

                async def status():
                    r = await c.get("/api/overview")
                    assert password.strip() not in r.text and "ciphertext" not in r.text
                    return r.json()["hosts"][0]

                async def ready(rev):
                    async with asyncio.timeout(25):
                        while True:
                            h = await status()
                            d = h["deployment"]
                            assert d["state"] != "failed", d["error"]
                            if (
                                h["online"]
                                and d["state"] == "ready"
                                and d["current"] == rev
                            ):
                                return h
                            await asyncio.sleep(0.15)

                h = await ready(first)
                assert h["health"]["version"] == "1.2.3" and len(calls) == 1
                checkout = home / "svr" / "Lumine_work"
                pidfile = checkout / ".worker.pid"
                assert pidfile.is_file()
                if migrate:
                    assert await asyncio.wait_for(legacy.wait(), 3) == -signal.SIGTERM
                    assert not list(home.glob("svr/Lumine-worker-*"))
                    assert (checkout / "sentinel").read_text() == "keep"
                    (checkout / "sentinel").unlink()
                identity = checkout / ".lumine" / "identity"
                config = checkout / ".lumine" / "worker.json"
                reference = h["config"]["reference"]
                assert identity.read_text().strip() == reference
                assert config.stat().st_mode & 0o777 == 0o600
                assert identity.stat().st_mode & 0o777 == 0o600
                saved = json.loads(config.read_text())
                assert saved["revision"] == first and saved["token"]
                assert password.strip() not in config.read_text()
                assert reference not in calls[0] and saved["token"] not in calls[0]
                assert not await asyncio.to_thread(
                    subprocess.check_output,
                    ["git", "status", "--porcelain"],
                    cwd=checkout,
                )
                original = pidfile.read_text()
                agent = next(
                    a["id"]
                    for a in (await c.get("/api/overview")).json()["agents"]
                    if a["host_id"] == host and a["engine"] == "codex"
                )
                await until(c, await submit(c, agent), ["completed"])
                disable = f"/api/hosts/{host}/disable"
                active = await submit(c, agent, "SLOW")
                await until(c, active, ["running"])
                stamp = {"updated_at": h["deployment"]["updated_at"]}
                assert (await c.post(disable, json=stamp)).status_code == 409
                assert pidfile.read_text() == original
                assert (
                    await c.post(endpoint, json={"target": first})
                ).status_code == 409
                assert (await c.post("/api/tasks/" + active + "/cancel")).is_success
                await until(c, active, ["cancelled"])
                monkeypatch.setattr(provision, "REVISION", second)
                assert (await status())["deployment"]["outdated"]
                await asyncio.sleep(2.25)
                assert len(calls) == 1 and pidfile.read_text() == original
                assert (
                    await c.post(endpoint, json={"target": first})
                ).status_code == 409
                assert (
                    await c.post(
                        f"/api/hosts?key={host}",
                        json={**h["config"], "deployment": settings},
                    )
                ).is_success
                assert (
                    await c.post(endpoint, json={"target": second})
                ).status_code == 202
                assert (
                    await c.post(endpoint, json={"target": second})
                ).status_code == 409
                assert not (await ready(second))["deployment"]["outdated"]
                assert len(calls) == 2 and pidfile.read_text() != original
                updated = json.loads(config.read_text())
                assert (
                    updated["token"] != saved["token"] and updated["revision"] == second
                )
                assert updated["token"] not in (checkout / ".worker.log").read_text()
                await until(c, await submit(c, agent), ["completed"])
                assert len(calls) == 2
                conflict = await asyncio.create_subprocess_shell(
                    provision.bootstrap({"target": first}),
                    env=env,
                    cwd=home,
                    stdin=asyncio.subprocess.PIPE,
                )
                await conflict.communicate(b"ANOTHER_HOST\n{}\n")
                assert conflict.returncode == 26
                assert json.loads(config.read_text()) == updated
                current = pidfile.read_text()
                # A copied config from another Worker must not displace this process.
                config.write_text(json.dumps(dict(updated, reference="OTHER")))
                attempt = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-I",
                    "scripts/launch_worker.py",
                    second,
                    cwd=checkout,
                    stdin=asyncio.subprocess.PIPE,
                )
                await attempt.communicate(json.dumps(updated).encode())
                assert attempt.returncode == 25
                assert pidfile.read_text() == current
                assert json.loads(config.read_text())["reference"] == "OTHER"
                os.kill(int(current), 0)
                config.write_text(json.dumps(updated))
                restart = await asyncio.create_subprocess_exec(
                    "sh",
                    "scripts/worker.sh",
                    cwd=checkout,
                    env=env,
                    stdin=asyncio.subprocess.DEVNULL,
                )
                assert await restart.wait() == 0
                assert pidfile.read_text() != current
                assert json.loads(config.read_text()) == updated
                await ready(second)
                await until(c, await submit(c, agent), ["completed"])
                assert password.strip() not in (await c.get("/api/users")).text
                assert (
                    password.strip()
                    not in (Path(pidfile.parent) / ".worker.log").read_text()
                )

                async def remove(expected):
                    current = await status()
                    response = await c.post(
                        disable,
                        json={"updated_at": current["deployment"]["updated_at"]},
                    )
                    assert response.status_code == 202, response.text
                    async with asyncio.timeout(18):
                        while True:
                            h = await status()
                            assert not h["config"]["enabled"]
                            if h["deployment"]["state"] not in (
                                "uninstalling",
                                "uninstall_queued",
                            ):
                                assert h["deployment"]["state"] == expected, h[
                                    "deployment"
                                ]["error"]
                                return h
                            await asyncio.sleep(0.2)

                pid = int(pidfile.read_text())
                project = home / "project"
                project.mkdir()
                keep = project / "keep"
                keep.write_text("safe")
                (checkout / ".env").write_text("user data")
                failure = await remove("uninstall_failed")
                assert "本地改动" in failure["deployment"]["error"]
                assert (checkout / ".env").read_text() == "user data"
                os.kill(pid, 0)
                (checkout / ".env").unlink()
                git("-C", str(checkout), "switch", "-qc", "local-work")
                git("-C", str(checkout), "commit", "--allow-empty", "-qm", "local")
                failure = await remove("uninstall_failed")
                assert "本地改动" in failure["deployment"]["error"]
                git("-C", str(checkout), "checkout", "--detach", second)
                await remove("uninstall_failed")  # Local branch still holds the commit.
                os.kill(pid, 0)
                git("-C", str(checkout), "branch", "-D", "local-work")
                identity.write_text("OTHER")
                failure = await remove("uninstall_failed")
                assert "身份" in failure["deployment"]["error"]
                os.kill(pid, 0)
                identity.write_text(reference)
                removed = await remove("uninstalled")
                assert not checkout.exists() and not removed["link"]
                with pytest.raises(ProcessLookupError):
                    os.kill(pid, 0)
                assert keep.read_text() == "safe"
                update = f"/api/hosts?key={host}"
                off = removed["config"]
                assert (
                    await c.post(update, json=dict(off, archived=True))
                ).status_code == 422
                reinstall = {"target": second, "reinstall": True}
                assert (await c.post(update, json=off)).is_success
                assert (await c.post(endpoint, json=reinstall)).status_code == 202
                await ready(second)
                assert json.loads(config.read_text())["token"] != updated["token"]
                await remove("uninstalled")
                assert not checkout.exists()
                assert (await c.delete(f"/api/hosts/{host}")).is_success
                with Store(dsn).session() as db:
                    for table in ("worker_deployments", "worker_links", "agents"):
                        assert not db.execute(
                            f"SELECT 1 FROM {table} WHERE host_id=%s", (host,)
                        ).fetchone()
        finally:
            if legacy and legacy.returncode is None:
                legacy.terminate()
                await asyncio.wait_for(legacy.wait(), 5)
            for pid in home.glob("svr/*/.worker.pid"):
                try:
                    os.kill(int(pid.read_text()), signal.SIGTERM)
                except ProcessLookupError:
                    pass
            server.should_exit = True
            await task

    asyncio.run(check())


def test_legacy_default_is_disabled_without_ssh(dsn, monkeypatch):
    from fastapi.testclient import TestClient

    from lumine.model import Agent
    from lumine.runner import Runner

    monkeypatch.setenv("LUMINE_PROVIDER", "codex")
    store = Store(dsn)
    # A pre-upgrade ENV host with an Agent and a historical task.
    runner = Runner(store, Agent())
    task = runner.create({"title": "old"}, uid=1)
    with TestClient(create_app(dsn, Agent())) as client:
        assert client.get("/api/health").is_success
        assert not client.app.state.runner.inventory.reserve()
        assert not client.app.state.runner.compatible(task)
        with store.session() as db:
            for table in ("hosts", "agents"):
                cfg = db.execute(f"SELECT config FROM {table}").fetchone()["config"]
                assert "archived" not in cfg and not cfg["enabled"]
        assert store.get(task["id"])["title"] == "old"


def test_uninstall_migration(dsn, migration):
    import psycopg
    from alembic import command

    command.downgrade(migration, "0013_native_timer")
    with psycopg.connect(dsn) as db:
        host = db.execute(
            "INSERT INTO hosts(config) VALUES('{}') RETURNING id"
        ).fetchone()[0]
        db.execute(
            """INSERT INTO worker_deployments
            (host_id,username,host_key,password_ciphertext,origin,codex_path,state,target)
            VALUES(%s,'test','test','test','test','test','ready','test')""",
            (host,),
        )
    command.upgrade(migration, "head")
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT state FROM worker_deployments").fetchone() == (
            "ready",
        )
        db.execute("UPDATE worker_deployments SET state='uninstalling'")
    with pytest.raises(Exception, match="请先完成 Worker 卸载"):
        command.downgrade(migration, "0013_native_timer")
    with psycopg.connect(dsn) as db:
        db.execute("UPDATE worker_deployments SET state='uninstalled'")
    command.downgrade(migration, "0013_native_timer")
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT state FROM worker_deployments").fetchone() == (
            "failed",
        )


def test_uninstall_does_not_signal_stale_pid(tmp_path):
    import os

    from lumine import uninstall_worker

    base = tmp_path / "svr"
    checkout = base / "Lumine_work"
    base.mkdir()
    data = {"reference": "TEST"}
    uninstall_worker.remove(data, base)
    checkout.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(SystemExit, match="26"):
        uninstall_worker.remove(data, base)
    checkout.unlink()
    checkout.mkdir()
    path = checkout / ".worker.pid"
    path.write_text(str(os.getpid()))
    with path.open() as pidfile:
        uninstall_worker.stop(checkout, pidfile)
    assert os.getpid() == int(path.read_text())


@pytest.mark.parametrize("case", ["release", "release_file", "during_stop", "identity"])
def test_uninstall_preserves_unexpected_files(tmp_path, monkeypatch, case):
    import subprocess

    from lumine import uninstall_worker

    root = tmp_path / "Lumine_work"
    root.mkdir()

    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@local",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=root,
            text=True,
        ).strip()

    git("init", "-q")
    git("remote", "add", "origin", "file:///example")
    (root / ".gitignore").write_text(
        "/.lumine/\n/.worker-releases/\n/.worker-launch.lock\n/.worker.pid\n"
    )
    git("add", ".gitignore")
    git("commit", "-qm", "initial")
    revision = git("rev-parse", "HEAD")
    private = root / ".lumine"
    private.mkdir()
    (private / "identity").write_text("TEST")
    release = root / ".worker-releases" / revision
    release.mkdir(parents=True)
    data = {
        "reference": "TEST",
        "projects": [],
        "tokens": [],
        "repo": "file:///example",
        "revisions": [revision],
    }
    if case == "identity":
        extra = private / "identity"
        monkeypatch.setattr(
            uninstall_worker, "stop", lambda *_: extra.write_text("keep")
        )
    elif case == "during_stop":
        extra = root / "new.txt"
        monkeypatch.setattr(
            uninstall_worker, "stop", lambda *_: extra.write_text("keep")
        )
    else:
        extra = (release if case == "release_file" else release.parent) / "notes.txt"
        extra.write_text("keep")
        monkeypatch.setattr(
            uninstall_worker, "stop", lambda *_: pytest.fail("unexpected stop")
        )
    with pytest.raises(SystemExit, match="26" if case == "identity" else "22"):
        uninstall_worker.remove(data, tmp_path)
    assert extra.read_text() == "keep"
