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
    # Prevent real Git, Docker or model downloads even if deployment logic changes.
    (tmp_path / "scripts").mkdir()
    for path in [
        Path("deploy.sh"),
        *[p.relative_to(ROOT) for p in (ROOT / "scripts").glob("*.sh")],
    ]:
        shutil.copy(ROOT / path, tmp_path / path)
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
  'docker compose config --environment') echo "LUMINE_BASE_URL=${ENDPOINT-https://provider.invalid/v1}" ;;
  'docker compose '*'pull lumine') exit "${PULL_EXIT:-0}" ;;
  'docker compose '*) ;;
  'sha256sum '*) cat >/dev/null ;;
  *) exit 99 ;;
esac
""")
    stub.chmod(0o755)
    for name in ("git", "docker", "curl", "sha256sum"):
        (tmp_path / name).symlink_to(stub)
    (tmp_path / "data/models").mkdir(parents=True)
    (tmp_path / "data/models/qwen.gguf").touch()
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
    "args,local",
    [
        (["deploy.sh"], True),
        (["deploy.sh", "--external"], False),
        (["scripts/start-local.sh"], True),
    ],
)
def test_deploy_pulls_exact_release(host, args, local):
    result, calls = host(*args)
    assert result.returncode == 0, result.stderr
    pull = next(i for i, c in enumerate(calls) if "pull lumine" in c)
    up = next(i for i, c in enumerate(calls) if " up " in c)
    assert pull < up
    assert calls[pull].endswith(f"{REPO}:sha-{REVISION}")
    assert calls[up].endswith(DIGEST)
    assert "--no-build" in calls[up] and "--pull never" in calls[up]
    assert ("--profile local" in calls[up]) is local
    assert not any("--build" in c or " down " in c for c in calls)


@pytest.mark.parametrize(
    "env",
    [
        {"ENDPOINT": ""},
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


def test_compose_has_no_build_path():
    compose = (ROOT / "compose.yaml").read_text()
    assert "build:" not in compose
    assert REPO in compose
