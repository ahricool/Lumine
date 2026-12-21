"""Replace only the locked Worker belonging to this checkout, then detach from SSH."""

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path


def launch():
    root = Path.cwd()
    releases = root / ".worker-releases"
    worker = str(releases / sys.argv[1] / "worker.py")
    data = json.loads(sys.stdin.readline())
    data["revision"] = sys.argv[1]
    with (
        open(".worker-launch.lock", "a") as guard,
        open(".worker.pid", "a+") as pidfile,
    ):
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
        with open(".worker.log", "ab") as log:
            child = subprocess.Popen(
                [sys.executable, "-I", worker, "--managed"],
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
