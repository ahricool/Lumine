"""One ephemeral PostgreSQL per test session, a fresh database per test."""

import os
import secrets
import subprocess
import time
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo


@pytest.fixture(scope="session")
def postgres():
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
def dsn(postgres):
    name = "test_" + uuid4().hex
    with psycopg.connect(postgres, autocommit=True) as db:
        db.execute(
            psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name))
        )
    return make_conninfo(postgres, dbname=name)
