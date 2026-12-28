"""Isolated browser lab. Local HTTP model simulator, real ASGI, Worker and Postgres."""

import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import psycopg
from alembic import command
from alembic.config import Config
from psycopg.conninfo import conninfo_to_dict
from test_platform import fake_cli

from lumine.users import hash_password


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, obj):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def do_GET(self):
        self.send({"data": [{"id": "lab-model"}]})

    def do_POST(self):
        key = self.path.split("/")[1]
        server = self.server
        with server.lock:
            server.calls += 1
            server.active[key] = server.active.get(key, 0) + 1
            server.peaks[key] = max(server.peaks.get(key, 0), server.active[key])
            server.peak = max(server.peak, sum(server.active.values()))
        try:
            self.respond()
        finally:
            with server.lock:
                server.active[key] -= 1

    def respond(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        name = body.get("response_format", {}).get("json_schema", {}).get("name")
        content = {
            "Policy": '{"mode":"depth","first":1,"width":2}',
            "Review": '{"score":85,"feedback":"请列举实例"}',
        }.get(name, "隔离测试服务返回的文本。")
        if "SLOW" in body["messages"][1]["content"]:
            time.sleep(4)
        time.sleep(0.25)
        self.send(
            {
                "model": "lab-model",
                "usage": {"total_tokens": 32, "cost_usd": 0.001},
                "choices": [{"message": {"content": content}}],
            }
        )


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stop(p):
    p.terminate()
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


@contextmanager
def lab(
    dsn,
    webport,
    replicas=1,
    real_cli=None,
    *,
    password=None,
    tls=False,
    project_roots=None,
    cli_paths=None,
    legacy_sessions=False,
):
    http = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    http.lock = threading.Lock()
    http.active = {}
    http.peaks = {}
    http.peak = http.calls = 0
    threading.Thread(target=http.serve_forever, daemon=True).start()
    scheme = "https" if tls else "http"
    worker_scheme = "wss" if tls else "ws"
    root = f"{scheme}://127.0.0.1:{webport}"
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        stack.callback(http.server_close)
        stack.callback(http.shutdown)
        tls_args = []
        verify = True
        if tls:
            cert, key = str(Path(tmp) / "test.crt"), str(Path(tmp) / "test.key")
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-days",
                    "1",
                    "-subj",
                    "/CN=localhost",
                    "-addext",
                    "subjectAltName=IP:127.0.0.1",
                    "-keyout",
                    key,
                    "-out",
                    cert,
                ],
                check=True,
                stderr=subprocess.DEVNULL,
            )
            tls_args = ["--ssl-certfile", cert, "--ssl-keyfile", key]
            verify = ssl.create_default_context(cafile=cert)
        cli = Path(tmp) / "codex"
        fake_cli(cli)
        auth = {
            "email": "test@localhost.org",
            "password": password or secrets.token_hex(24),
        }
        with psycopg.connect(dsn) as db:
            db.execute(
                "UPDATE users SET email=%s,password_hash=%s WHERE role='admin'",
                (auth["email"], hash_password(auth["password"])),
            )
            db.execute(
                "INSERT INTO users(username,email,role) VALUES('访客','guest@localhost.org','user')"
            )
        pg = {
            "PG" + ("DATABASE" if k == "dbname" else k.upper()): v
            for k, v in conninfo_to_dict(dsn).items()
        }
        env = {
            **{
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("LUMINE_", "LLM_CLI_", "PG"))
            },
            **pg,
            "PYTHONPATH": "src:tests" if legacy_sessions else "src",
            "LUMINE_PROVIDER": "api",
            "LUMINE_API_KEY": secrets.token_hex(20),
            "LUMINE_MODEL": "lab-model",
            "SECRET_KEY": secrets.token_hex(32),
            "LUMINE_BASE_URL": f"http://127.0.0.1:{http.server_port}/v1",
            "LUMINE_RESOURCE_EAST_TOKEN": secrets.token_hex(32),
            "LUMINE_RESOURCE_WEST_TOKEN": secrets.token_hex(32),
        }

        for name in ("CLOUD", "SHARED"):
            prefix = "LUMINE_RESOURCE_" + name + "_"
            env[prefix + "BASE_URL"] = f"http://127.0.0.1:{http.server_port}/{name}"
            env[prefix + "API_KEY"] = (
                env["LUMINE_API_KEY"] if name == "SHARED" else secrets.token_hex(24)
            )
            env[prefix + "MODEL"] = "lab-model"

        environments = {}

        def restart(old):
            new = subprocess.Popen(old.args, env=environments.get(old, env))
            stack.callback(stop, new)
            return new

        servers = []
        for i in range(replicas):
            addr = webport if i == 0 else port()
            server = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "legacy_sessions:app" if legacy_sessions else "lumine.api:app",
                    "--port",
                    str(addr),
                    "--no-access-log",
                    "--log-level",
                    "warning",
                    *tls_args,
                ],
                env=env,
            )
            stack.callback(stop, server)
            servers.append((server, addr))
        client = stack.enter_context(
            httpx.Client(
                base_url=root,
                verify=verify,
                headers={"X-Lumine": "agent"},
                trust_env=False,
                timeout=10,
            )
        )
        for _, addr in servers:
            for _ in range(200):
                try:
                    if client.get(f"{scheme}://127.0.0.1:{addr}/api/health").is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
        client.post("/api/v1/auth/login", json=auth).raise_for_status()
        workers = []
        for i, name in enumerate(["EAST", "WEST"]):
            h = client.post(
                "/api/hosts",
                json={
                    "name": name,
                    "transport": "worker",
                    "runtime": "codex",
                    "reference": name,
                    "capacity": 2 - i,
                },
            )
            h.raise_for_status()
            key = h.json()["id"]
            wenv = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("LUMINE_", "PG"))
            }
            # Never expose the developer's installed CLIs to fixture prompts.
            for engine in ("agy", "claude"):
                wenv["LLM_CLI_" + engine.upper() + "_PATH"] = (
                    (cli_paths or {}).get(engine, "") if i == 0 else ""
                )
            if project_roots:
                wenv["LUMINE_PROJECT_ROOTS"] = project_roots
            if tls:
                wenv["SSL_CERT_FILE"] = cert
            wenv.update(
                LUMINE_WORKER_TOKEN=env[f"LUMINE_RESOURCE_{name}_TOKEN"],
                LLM_CLI_CODEX_PATH=str(real_cli or cli),
                LUMINE_WORKER_URL=f"{worker_scheme}://127.0.0.1:{servers[-1][1]}/api/worker/{key}",
            )
            worker = subprocess.Popen(
                [sys.executable, "src/lumine/worker.py"], env=wenv
            )
            stack.callback(stop, worker)
            environments[worker] = wenv
            workers.append(worker)
            for _ in range(120):
                targets = [
                    a
                    for a in client.get("/api/overview").json()["agents"]
                    if a["host_id"] == key
                ]
                if targets or (
                    i == 1
                    and any(
                        h["id"] == key and h["online"]
                        for h in client.get("/api/overview").json()["hosts"]
                    )
                ):
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("Worker did not report an executor")
            if i == 0 and cli_paths is None:
                # Existing sessions may still reference a second, pre-discovery Codex profile.
                from psycopg.types.json import Jsonb

                from lumine.resources import AgentSpec

                with psycopg.connect(dsn) as db:
                    db.execute(
                        "INSERT INTO agents(host_id,config) VALUES(%s,%s)",
                        (
                            key,
                            Jsonb(AgentSpec(host_id=key, name="legacy").model_dump()),
                        ),
                    )
        client.meter = http
        client.restart = restart
        yield client, workers, servers


if __name__ == "__main__":
    from conftest import postgres

    dbs = postgres.__wrapped__()
    dsn = next(dbs)
    try:
        config = Config("alembic.ini")
        config.attributes["dsn"] = dsn
        os.environ["LUMINE_DB"] = "/dev/null/nonexistent"
        command.upgrade(config, "head")
        password = secrets.token_hex(24)
        with lab(dsn, 18741, password=password):
            subprocess.run(
                ["node", "scripts/console.mjs"],
                cwd="web",
                input=password,
                text=True,
                check=True,
            )
    finally:
        dbs.close()
