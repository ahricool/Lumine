"""Replace only the locked Worker belonging to this checkout, then detach from SSH."""

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def save_config(path, data):
    # Replace in one step. Neither interrupted writes nor a permissive caller
    # umask should expose a partially written bearer token.
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        try:
            json.dump(data, tmp)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def launch():
    root = Path.cwd()
    target = root.with_name("Lumine_work")
    private = Path(".lumine")
    identity = private / "identity"
    config = private / "worker.json"
    restart = sys.argv[2:] == ["--restart"]
    revision = sys.argv[1]
    if (
        not re.fullmatch(r"[0-9a-f]{40}", revision)
        or private.is_symlink()
        or identity.is_symlink()
        or config.is_symlink()
    ):
        raise ValueError
    reference = identity.read_text().strip()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", reference):
        raise ValueError
    if root != target and (
        restart or root.name != "Lumine-worker-" + reference or os.path.lexists(target)
    ):
        raise ValueError
    releases = root / ".worker-releases"
    release = target / ".worker-releases" / revision
    with (
        open(".worker-launch.lock", "a") as guard,
        open(".worker.pid", "a+") as pidfile,
    ):
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Check both copies before signalling a process, including on rotation.
        saved = None
        if config.exists():
            if not config.is_file():
                raise ValueError
            saved = json.loads(config.read_text())
            if not isinstance(saved, dict) or saved.get("reference") != reference:
                raise ValueError
        if restart:
            if (
                not saved
                or config.stat().st_mode & 0o077
                or saved.get("revision") != revision
            ):
                raise ValueError
            data = saved
        else:
            data = json.loads(sys.stdin.readline())
            if not isinstance(data, dict) or data.get("reference") != reference:
                raise ValueError
            data.update(revision=revision, reference=reference)
        if not data.get("url") or not data.get("token"):
            raise ValueError
        # The child inherits the lock for its entire lifetime. A stale PID alone
        # never authorizes signalling a process.
        for attempt in range(101):
            try:
                fcntl.flock(pidfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt in (0, 80):
                    pidfile.seek(0)
                    pid = int(pidfile.read())
                    if pid <= 1:
                        raise ValueError
                    args = subprocess.check_output(
                        ["ps", "-ww", "-p", str(pid), "-o", "command="], text=True
                    ).strip()
                    if not re.search(
                        r" -I "
                        + re.escape(str(releases))
                        + r"/[0-9a-f]{40}/worker[.]py --managed$",
                        args,
                    ):
                        raise ValueError
                    os.kill(pid, signal.SIGTERM if attempt == 0 else signal.SIGKILL)
                time.sleep(0.1)
        else:
            raise TimeoutError
        # Keep the live Worker's paths valid through setup and PID verification.
        if root != target:
            root.rename(target)
        if not restart:
            save_config(config, data)
        with open(".worker.log", "ab") as log:
            child = subprocess.Popen(
                [release / "venv/bin/python", "-I", release / "worker.py", "--managed"],
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=log,
                start_new_session=True,
                pass_fds=(pidfile.fileno(),),
            )
            pidfile.truncate(0)
            pidfile.write(str(child.pid))
            pidfile.flush()
            child.stdin.write((json.dumps(data) + "\n").encode())
            child.stdin.close()
            time.sleep(0.3)
            if child.poll() is not None:
                raise RuntimeError


if __name__ == "__main__":
    try:
        launch()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        sys.exit(25)
