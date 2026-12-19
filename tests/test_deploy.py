"""Exercise the deployment entry points without starting containers or using GHCR."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REVISION = "a" * 40
REPO = "ghcr.io/ahricool/lumine"
DIGEST = f"{REPO}@sha256:{'b' * 64}"


@pytest.fixture
def host(tmp_path):
    # Prevent real Git, Docker or API calls even if deployment logic changes.
    (tmp_path / "scripts").mkdir()
    for path in [
        Path("deploy.sh"),
        Path("scripts/network.py"),
        *[p.relative_to(ROOT) for p in (ROOT / "scripts").glob("*.sh")],
    ]:
        shutil.copy(ROOT / path, tmp_path / path)
    (tmp_path / ".env").touch()
    stub = tmp_path / "stub"
    stub.write_text("""#!/usr/bin/env bash
set -eu
echo "${0##*/} $* ${LUMINE_IMAGE:-}" >> "$LOG"
case "${0##*/} $*" in
  'git branch --show-current') echo "${BRANCH:-main}" ;;
  'git pull '*) exit "${GIT_EXIT:-0}" ;;
  'git status '*) echo "${DIRTY:-}" ;;
  'git rev-parse FETCH_HEAD') echo "${REMOTE:-$REVISION}" ;;
  'git rev-parse '*) echo "$REVISION" ;;
  'docker image inspect '*RepoDigests*) echo "$DIGEST" ;;
  'docker image inspect '*revision*) echo "${LABEL:-$REVISION}" ;;
  'docker compose config --format json') test "${NETWORK_EXIT:-0}" = 0 || exit 1
    echo '{"x-lumine-network":{"bind":"127.0.0.1","port":"8310","sg":""}}' ;;
  'docker compose run '*alembic*) exit "${MIGRATE_EXIT:-0}" ;;
  'docker compose pull postgres') exit "${DB_PULL_EXIT:-0}" ;;
  'docker compose up '*postgres) exit "${DB_UP_EXIT:-0}" ;;
  'docker compose run '*) exit "${CONFIG_EXIT:-0}" ;;
  'docker compose '*'pull lumine') exit "${PULL_EXIT:-0}" ;;
  'docker compose '*) ;;
  *) exit 99 ;;
esac
""")
    stub.chmod(0o755)
    for name in ("git", "docker"):
        (tmp_path / name).symlink_to(stub)
    log = tmp_path / "commands"
    log.touch()

    def execute(*args, **env):
        result = subprocess.run(
            ["bash", *args],
            cwd=tmp_path,
            capture_output=True,
            check=False,
            text=True,
            env={
                **os.environ,
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "LOG": str(log),
                "REVISION": REVISION,
                "DIGEST": DIGEST,
                **env,
            },
        )
        return result, log.read_text().splitlines()

    return execute


@pytest.mark.parametrize(
    "args",
    [
        ["deploy.sh"],
        ["deploy.sh", "--external"],
        ["scripts/run-image.sh", "external"],
        ["scripts/run-image.sh"],
    ],
)
def test_deploy_pulls_exact_release(host, args):
    result, calls = host(*args)
    assert result.returncode == 0, result.stderr
    pull = next(i for i, c in enumerate(calls) if "pull lumine" in c)
    db = next(i for i, c in enumerate(calls) if "--wait postgres " in c)
    up = next(i for i, c in enumerate(calls) if "--wait lumine " in c)
    assert any("pull postgres" in c for c in calls[:db])
    assert "--force-recreate" not in calls[db]
    assert "--no-deps" in calls[up]
    assert ".venv/bin/alembic upgrade head" in "\n".join(calls[db:up])
    check = next(i for i, c in enumerate(calls) if "compose run " in c)
    assert pull < check < db < up
    assert "--pull never" in calls[check] and "--rm" in calls[check]
    assert "Agent().config_error" in "\n".join(calls[check:up])
    assert calls[pull].endswith(f"{REPO}:sha-{REVISION}")
    assert calls[up].endswith(DIGEST)
    assert "--no-build" in calls[up] and "--pull never" in calls[up]
    assert "--profile" not in calls[up]
    assert "--wait lumine " in calls[up]
    assert not any("--build" in c or " down " in c for c in calls)


@pytest.mark.parametrize(
    "env",
    [
        {"CONFIG_EXIT": "1"},
        {"NETWORK_EXIT": "1"},
        {"PULL_EXIT": "1"},
        {"LABEL": "wrong"},
        {"DIGEST": ""},
        {"DIGEST": "other@sha256:" + "b" * 64},
    ],
)
def test_failed_release_never_replaces_containers(host, env):
    result, calls = host("deploy.sh", "--external", **env)
    assert result.returncode != 0
    assert not any(" up " in c or " down " in c for c in calls)


@pytest.mark.parametrize(
    "env",
    [
        {"BRANCH": "other"},
        {"DIRTY": " M compose.yaml"},
        {"REMOTE": "old"},
        {"GIT_EXIT": "1"},
    ],
)
def test_deploy_rejects_unsynced_checkout(host, env):
    result, calls = host("deploy.sh", **env)
    assert result.returncode != 0
    assert not any(c.startswith("docker ") for c in calls)


def test_retired_local_mode_cannot_silently_switch_to_api(host):
    result, calls = host("scripts/run-image.sh", "local")
    assert result.returncode == 2
    assert not calls


def test_compose_has_no_build_path():
    compose = (ROOT / "compose.yaml").read_text()
    assert "build:" not in compose
    assert REPO in compose
    assert "profiles:" not in compose
    assert "image: postgres:19-alpine" in compose
    assert "condition: service_healthy" in compose
    assert "pgdata:/var/lib/postgresql" in compose
    assert "ports:" not in compose.split("  lumine:")[0]
    assert "./.env:/app/.env:ro" in compose
    assert "LLM_CLI_SSH_PASSWORD" not in compose
    assert "LUMINE_API_KEY" not in compose


@pytest.mark.parametrize("failure", ["DB_PULL_EXIT", "DB_UP_EXIT", "MIGRATE_EXIT"])
def test_database_failure_does_not_replace_app(host, failure):
    result, calls = host("deploy.sh", **{failure: "1"})
    assert result.returncode != 0
    assert not any("--wait lumine " in c or " down " in c for c in calls)
