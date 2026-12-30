"""Standalone removal helper sent over the pinned SSH connection (also for old Workers)."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path


def require(ok, code=26):
    if not ok:
        raise SystemExit(code)


def locked(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, "r+")


def managed_processes(root):
    listing = subprocess.check_output(["ps", "-awwxo", "pid=,command="], text=True)
    pattern = (
        r" -I "
        + re.escape(str(root))
        + r"/\.worker-releases/[0-9a-f]{40}/worker\.py --managed$"
    )
    return {
        int(line.split()[0])
        for line in listing.splitlines()
        if re.search(pattern, line)
    }


def stop(root, pidfile):
    # launch_worker.py passes the exclusive PID lock to the child. A stale
    # PID file by itself is never permission to signal a process.
    for attempt in range(101):
        try:
            fcntl.flock(pidfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not attempt:
                pid = int(pidfile.read())
                require(pid > 1 and managed_processes(root) == {pid}, 25)
                os.kill(pid, signal.SIGTERM)
        else:
            if not managed_processes(root):
                return
        time.sleep(0.1)
    raise SystemExit(25)


def check_contents(root, data, config_exists):
    for name in (
        ".git",
        ".lumine",
        ".lumine/identity",
        ".lumine/worker.json",
        ".worker-launch.lock",
        ".worker.pid",
        ".worker-releases",
    ):
        require(not (root / name).is_symlink())
    require((root / ".git").is_dir())
    private = root / ".lumine"
    require((private / "identity").read_text().strip() == data["reference"])
    config = private / "worker.json"
    require(config.exists() == config_exists)
    if config_exists:
        saved = json.loads(config.read_text())
        require(saved["reference"] == data["reference"])
        require(saved["url"].endswith("/api/worker/" + str(data["host"])))
        # A delayed uninstall must not remove a subsequent installation.
        require(hashlib.sha256(saved["token"].encode()).hexdigest() in data["tokens"])
    require({p.name for p in private.iterdir()} <= {"identity", "worker.json"}, 22)
    # Git collapses the entire ignored releases directory into a single line.
    # Only venv and bytecode caches are opaque, disposable runtime data.
    releases = root / ".worker-releases"
    if releases.exists():
        modules = {
            "worker.py",
            "probe.py",
            "codex_host.py",
            "project_tools.py",
            "project_codex.py",
            "cli_turn.py",
            "native_cli.py",
            "native_turn.py",
            "model_options.py",
            "slash.py",
        }
        for release in releases.iterdir():
            require(
                re.fullmatch("[0-9a-f]{40}", release.name)
                and not release.is_symlink()
                and release.is_dir(),
                22,
            )
            for entry in release.iterdir():
                require(
                    not entry.is_symlink()
                    and (
                        (entry.name in modules and entry.is_file())
                        or (entry.name in {"venv", "__pycache__"} and entry.is_dir())
                    ),
                    22,
                )

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True).rstrip()

    require(git("remote", "get-url", "origin") == data["repo"])
    require(len(git("worktree", "list", "--porcelain").split("\n\n")) == 1, 22)
    # A clean worktree can still contain unpublished commits or a stash.
    require(git("rev-parse", "HEAD") in data["revisions"], 22)
    remote = git("for-each-ref", "--format=%(objectname)", "refs/remotes/origin")
    local = git("for-each-ref", "--format=%(objectname)", "refs/heads", "refs/stash")
    require(
        set(local.splitlines()) <= set(remote.splitlines()) | set(data["revisions"]), 22
    )
    allowed = {
        ".lumine/",
        ".worker-releases/",
        ".worker.log",
        ".worker.pid",
        ".worker-launch.lock",
    }
    changes = git("status", "--porcelain", "--ignored", "--untracked-files=normal")
    require(
        all(
            line.startswith("!! ") and line[3:] in allowed
            for line in changes.splitlines()
        ),
        22,
    )


def remove(data, base):
    root = base / "Lumine_work"
    reference = data["reference"]
    require(re.fullmatch("[A-Z][A-Z0-9_]{0,31}", reference))
    require(not os.path.lexists(base / ("Lumine-worker-" + reference)))
    if not os.path.lexists(root):
        require(not managed_processes(root), 25)
        return
    require(root.is_dir() and not root.is_symlink())
    require(
        not any(Path(p) == root or root in Path(p).parents for p in data["projects"]),
        22,
    )
    config_exists = (root / ".lumine/worker.json").exists()
    if not config_exists:
        require(not any(data["tokens"]) or not (root / ".worker.pid").exists())

    check_contents(root, data, config_exists)
    with (
        locked(root / ".worker-launch.lock") as guard,
        locked(root / ".worker.pid") as pidfile,
    ):
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stop(root, pidfile)
        require(
            not root.is_symlink()
            and os.path.samefile(guard.fileno(), root / ".worker-launch.lock")
        )
        # SIGTERM can take up to ten seconds. Check again for files created
        # while the Worker was shutting down, with both locks still held.
        check_contents(root, data, config_exists)
        shutil.rmtree(root)


def main():
    os.umask(0o077)
    data = json.load(sys.stdin)
    base = Path.home() / "svr"
    require(not base.is_symlink())
    if not base.exists():
        require(not managed_processes(base / "Lumine_work"), 25)
        return
    lock = base / ".lumine-worker-install.lock"
    try:
        lock.mkdir()
    except FileExistsError:
        raise SystemExit(27) from None
    try:
        remove(data, base.resolve())
    finally:
        lock.rmdir()


if __name__ == "__main__":
    main()
