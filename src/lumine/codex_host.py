"""One-shot SSH command. Runs with the host's Python standard library."""

import json
import os
import re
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
    timeout = max(1, min(int(request.get("timeout", timeout)), 86400))
    args = [
        os.path.expanduser(request["path"]),
        "exec",
        "--color",
        "never",
        "-c",
        "notify=[]",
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
    if request.get("model"):
        args.extend(["--model", request["model"]])
    for feature in (
        "shell_tool",
        "unified_exec",
        "apps",
        "plugins",
        "hooks",
        "image_generation",
        "view_image",
        "memories",
    ):
        args.extend(["--disable", feature])
    with tempfile.TemporaryDirectory(
        prefix="lumine-", dir=request.get("directory")
    ) as work:
        # User config supplies the model. Disable configured MCP tools for this call.
        servers = subprocess.check_output(
            [args[0], "mcp", "list", "--json", "--disable=plugins", "--disable=apps"],
            cwd=work,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
        for server in json.loads(servers):
            name = server["name"]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                return 1
            args.extend(["-c", f"mcp_servers.{name}.enabled=false"])
        if select.select([sys.stdin], [], [], 0)[0]:
            return 130
        if request["schema"]:
            Path(work, "schema.json").write_text(json.dumps(request["schema"]))
            args.extend(["--output-schema", "schema.json"])
        with tempfile.TemporaryFile() as prompt, tempfile.TemporaryFile() as log:
            prompt.write(request["prompt"].encode())
            prompt.seek(0)
            proc = subprocess.Popen(
                [*args, "-"],
                cwd=work,
                stdin=prompt,
                stdout=subprocess.DEVNULL,
                stderr=log,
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
                    return 125 if proc.returncode < 0 else 1
                answer = Path(work, "answer.txt").read_text(encoding="utf-8")
                # Only inspect the CLI header, never model-generated text.
                log.seek(0)
                header = (b"\n" + log.read(16384)).partition(b"\nuser\n")[0]
                match = re.search(rb"(?m)^model: (\S+)\nprovider: (\S+)$", header)
                if not match:
                    return 65
                model, provider = (value.decode() for value in match.groups())
                print(json.dumps([model, provider, answer]))
            finally:
                if proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()


if __name__ == "__main__":
    sys.exit(main())
