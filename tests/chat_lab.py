"""Disposable browser lab, never connects to a configured control center.

Run after pnpm build. CHAT_LAB_IMAGE names a locally built Lumine image.
Only its Python dependencies are used. Bind mounts provide the current code.
"""

import json
import os
import secrets
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

import httpx

IMAGE = os.environ.get("CHAT_LAB_IMAGE", "lumine:check")
ROOT = Path(__file__).resolve().parent.parent


def docker(*args, **kwargs):
    return subprocess.check_output(["docker", *args], text=True, **kwargs).strip()


@contextmanager
def isolated():
    """Share loopback only. Each Worker has its own /projects mount."""
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:

        def run(image, args, *command, **env):
            proc = docker(
                "run",
                "--rm",
                "-d",
                "--pull=never",
                *(v for k in env for v in ("-e", k)),
                *args,
                image,
                *command,
                env={**os.environ, **env},
            )
            stack.callback(
                subprocess.run,
                ["docker", "rm", "-f", proc],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return proc

        pg = secrets.token_hex(24)
        db = run(
            "postgres:19-alpine",
            ["--tmpfs", "/var/lib/postgresql", "-p", "127.0.0.1::8000"],
            POSTGRES_PASSWORD=pg,
        )
        addr = docker("port", db, "8000/tcp")
        assert addr.startswith("127.0.0.1:")
        url = "http://" + addr
        for _ in range(100):
            if (
                subprocess.run(
                    [
                        "docker",
                        "exec",
                        db,
                        "pg_isready",
                        "-h",
                        "127.0.0.1",
                        "-U",
                        "postgres",
                    ],
                    check=False,
                    stdout=subprocess.DEVNULL,
                ).returncode
                == 0
            ):
                break
            time.sleep(0.1)

        common = ["--network", f"container:{db}", "-v", f"{ROOT}/src:/app/src:ro"]
        tokens = {k: secrets.token_hex(32) for k in ("EAST", "WEST")}
        controller = run(
            IMAGE,
            [
                *common,
                "-v",
                f"{ROOT}/migrations:/app/migrations:ro",
                "-v",
                f"{ROOT}/web/dist:/app/web/dist:ro",
            ],
            PGHOST="127.0.0.1",
            PGUSER="postgres",
            PGPASSWORD=pg,
            PGDATABASE="postgres",
            LUMINE_PROVIDER="codex",
            SECRET_KEY=secrets.token_hex(32),
            **{f"LUMINE_RESOURCE_{k}_TOKEN": v for k, v in tokens.items()},
        )
        client = stack.enter_context(
            httpx.Client(base_url=url, headers={"X-Lumine": "agent"}, trust_env=False)
        )
        for _ in range(120):
            try:
                if client.get("/api/health").is_success:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError("test server did not start")

        auth = {"email": "test@localhost.org", "password": secrets.token_hex(20)}
        docker(
            "exec",
            "-i",
            controller,
            ".venv/bin/python",
            "-c",
            """import sys,json
from lumine.users import hash_password
from lumine.store import Store
cfg=json.load(sys.stdin)
with Store().connect() as db:
    db.execute("UPDATE users SET email=%s,password_hash=%s WHERE role='admin'",(cfg['email'],hash_password(cfg['password'])))""",
            input=json.dumps(auth),
        )
        client.post("/api/v1/auth/login", json=auth).raise_for_status()
        fixtures = []
        workers = {}
        for name, token in tokens.items():
            home = Path(tmp) / name
            for folder in ["app", "docs"]:
                repo = home / folder
                repo.mkdir(parents=True)
                repo.chmod(0o777)
                (repo / "README.md").write_text(f"""## {name} · {folder}

这是本机项目，使用以下命令启动。

```bash
uv sync --frozen
uv run uvicorn src.main:app
```

> 隔离测试项目，内容来自该主机的 README。
""")
            hid = (
                client.post(
                    "/api/hosts",
                    json={
                        "name": name,
                        "reference": name,
                        "transport": "worker",
                        "runtime": "codex",
                        "capacity": 2,
                    },
                )
                .raise_for_status()
                .json()["id"]
            )
            workers[name] = run(
                IMAGE,
                [
                    *common,
                    "-v",
                    f"{home}:/projects:rw",
                    "-v",
                    f"{ROOT}/tests/stream_cli.py:/stream-cli:ro",
                    "-v",
                    f"{ROOT}/tests/chat_cli.py:/fixture-cli:ro",
                ],
                ".venv/bin/python",
                "src/lumine/worker.py",
                LUMINE_WORKER_URL=f"ws://127.0.0.1:8000/api/worker/{hid}",
                LUMINE_WORKER_TOKEN=token,
                LLM_CLI_CODEX_PATH="/fixture-cli",
                LLM_CLI_AGY_PATH="/stream-cli",
                LLM_CLI_CLAUDE_PATH="/stream-cli",
                LUMINE_PROJECT_ROOTS="/projects",
            )
            fixtures.append({"name": name, "id": hid})
        for _ in range(150):
            hosts = client.get("/api/overview").json()["hosts"]
            if len(hosts) == 2 and all(
                h["online"] and h["health"].get("projects") for h in hosts
            ):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("project Workers did not connect")

        targets = client.get("/api/overview").json()["agents"]
        for fixture in fixtures:
            fixture["agents"] = {
                a["config"]["name"]: a["id"]
                for a in targets
                if a["host_id"] == fixture["id"]
            }
            assert list(fixture["agents"]) == [
                "Codex",
                "Antigravity (agy)",
                "Claude Code",
            ]

        def check_offline():
            # Both browser-registered directories have the same path. Lose EAST
            # after the page closes and leave the WEST Worker connected.
            sessions = client.get("/api/sessions").raise_for_status().json()["sessions"]
            sid = next(
                s["id"]
                for s in sessions
                if s["host_name"] == "EAST" and s["path"] == "/projects/app"
            )
            path = f"/api/sessions/{sid}"
            before = client.get(path).raise_for_status().json()["messages"]
            assert before
            docker("kill", workers["EAST"])
            for _ in range(250):
                current = client.get(path).raise_for_status().json()
                if "离线" in current["session"]["reason"]:
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("Offline Worker was not detected")
            assert current["messages"] == before
            hosts = client.get("/api/overview").raise_for_status().json()["hosts"]
            assert any(h["config"]["name"] == "WEST" and h["online"] for h in hosts)
            response = client.post(
                path + "/messages",
                json={"client_id": str(uuid4()), "content": "read project"},
            )
            assert response.status_code == 409 and "离线" in response.text
            assert client.get(path).raise_for_status().json()["messages"] == before
            print("EAST offline, history intact, WEST available, no fallback")

        yield {"url": url, "auth": auth, "hosts": fixtures}, check_offline


if __name__ == "__main__":
    with isolated() as (settings, check_offline):
        subprocess.run(
            ["node", "scripts/chat.mjs"],
            cwd=ROOT / "web",
            input=json.dumps(settings),
            text=True,
            check=True,
        )
        check_offline()
