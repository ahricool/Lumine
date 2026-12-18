"""One-shot SSH command. Runs with the host's Python standard library."""

import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def main(timeout=180):
    # Run cleanup even when the remote shell signals a disconnect.
    signal.signal(signal.SIGHUP, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    # A single JSON line carries all data. EOF after that means the caller left.
    request = json.loads(sys.stdin.buffer.readline())
    args = [
        os.path.expanduser(request["path"]),
        "exec",
        "--model",
        request["model"],
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--ephemeral",
        "--sandbox",
        "read-only",
        "--no-subagents",
        "-c",
        'approval_policy="never"',
        "-c",
        'web_search="disabled"',
        "-c",
        "project_doc_max_bytes=0",
        "--output-last-message",
        "answer.txt",
    ]
    for feature in (
        "shell_tool",
        "unified_exec",
        "apps",
        "hooks",
        "image_generation",
        "view_image",
        "memories",
    ):
        args.extend(["--disable", feature])
    with tempfile.TemporaryDirectory(prefix="lumine-") as work:
        if request["schema"]:
            Path(work, "schema.json").write_text(json.dumps(request["schema"]))
            args.extend(["--output-schema", "schema.json"])
        with tempfile.TemporaryFile() as prompt:
            prompt.write(request["prompt"].encode())
            prompt.seek(0)
            proc = subprocess.Popen(
                [*args, "-"],
                cwd=work,
                stdin=prompt,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                deadline = time.monotonic() + timeout
                while proc.poll() is None:
                    if time.monotonic() >= deadline:
                        return 124
                    if select.select([sys.stdin], [], [], 0.2)[0]:
                        return 130
                if proc.returncode:
                    return 1
                answer = Path(work, "answer.txt").read_text(encoding="utf-8")
                print(json.dumps(answer))
            finally:
                if proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()


if __name__ == "__main__":
    sys.exit(main())
