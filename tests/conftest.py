"""One ephemeral PostgreSQL per test session, a fresh database per test."""

import os
import secrets
import subprocess
import time
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg.conninfo import make_conninfo


@pytest.fixture(scope="session")
def postgres():
    yield from isolated_postgres()


def isolated_postgres(*options):
    password = secrets.token_hex(24)
    container = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "--tmpfs",
            "/var/lib/postgresql",
            "-p",
            "127.0.0.1::5432",
            "-e",
            "POSTGRES_PASSWORD",
            "postgres:19-alpine",
            *options,
        ],
        env={**os.environ, "POSTGRES_PASSWORD": password},
        text=True,
    ).strip()
    try:
        address = subprocess.check_output(
            ["docker", "port", container, "5432/tcp"], text=True
        ).strip()
        admin = make_conninfo(
            host="127.0.0.1",
            port=address.split(":")[-1],
            dbname="postgres",
            user="postgres",
            password=password,
            connect_timeout=2,
        )
        deadline = time.monotonic() + 45
        while True:
            try:
                with psycopg.connect(admin) as db:
                    assert db.info.server_version // 10000 == 19
                break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)
        yield admin
    finally:
        subprocess.run(["docker", "stop", container], check=True)


@pytest.fixture
def empty_dsn(postgres):
    name = "test_" + uuid4().hex
    with psycopg.connect(postgres, autocommit=True) as db:
        db.execute(
            psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name))
        )
    return make_conninfo(postgres, dbname=name)


@pytest.fixture
def migration(empty_dsn, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMINE_DB", str(tmp_path / "agent.db"))
    config = Config("alembic.ini")
    config.attributes["dsn"] = empty_dsn
    return config


@pytest.fixture
def dsn(empty_dsn, migration):
    command.upgrade(migration, "head")
    return empty_dsn


@pytest.fixture
def sign_in(dsn):
    with psycopg.connect(dsn) as db:
        email = db.execute("SELECT email FROM users WHERE role='admin'").fetchone()[0]

    async def login(client):
        credentials = {"email": email, "password": "test-only"}
        path = "/api/v1/auth/login"
        from lumine.users import hash_password

        with psycopg.connect(dsn) as db:
            db.execute(
                "update users set password_hash=%s where email=%s",
                (hash_password("test-only"), email),
            )
        assert (await client.post(path, json=credentials)).status_code == 200

    return login
