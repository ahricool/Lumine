"""Standalone POSIX SSH inventory. No shell, no arbitrary command arguments."""

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path


def output(*args):
    try:
        return subprocess.check_output(
            args, stderr=subprocess.DEVNULL, timeout=3, text=True
        ).strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def sample():
    return list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))


def main():
    req = json.loads(sys.stdin.readline())
    result = {
        "os": platform.system(),
        "arch": platform.machine(),
        "cores": os.cpu_count(),
    }
    if result["os"] == "Linux":
        mem = {
            k: int(n) * 1024
            for k, n in re.findall(
                r"^(\w+):\s+(\d+)", Path("/proc/meminfo").read_text(), re.MULTILINE
            )
        }
        result.update(
            memory=mem["MemTotal"], memory_used=mem["MemTotal"] - mem["MemAvailable"]
        )
        first = sample()
        time.sleep(0.2)
        changes = [a - b for a, b in zip(sample(), first)]
        if sum(changes):
            result["cpu"] = round(100 * (1 - sum(changes[3:5]) / sum(changes)), 1)
        cards = output("nvidia-smi", "--query-gpu=name", "--format=csv,noheader")
        result["gpu"] = cards[:500]
        if not cards:
            result["gpu"] = [
                line[:120]
                for line in output("lspci").splitlines()
                if re.search("VGA|3D controller|Display controller", line)
            ][:8]
    elif result["os"] == "Darwin":
        result["memory"] = int(output("sysctl", "-n", "hw.memsize"))
        vm = output("vm_stat")
        free = sum(
            int(n)
            for n in re.findall(r"Pages (?:free|inactive|speculative):\s+(\d+)", vm)
        )
        result["memory_used"] = result["memory"] - free * os.sysconf("SC_PAGE_SIZE")
        idle = re.search(r"([\d.]+)% idle", output("top", "-l", "1", "-n", "0"))
        if idle:
            result["cpu"] = round(100 - float(idle[1]), 1)
        result["gpu"] = re.findall(
            r"Chipset Model: (.+)", output("system_profiler", "SPDisplaysDataType")
        )
    disk = shutil.disk_usage(os.getcwd())
    result.update(disk=disk.total, disk_used=disk.used)
    result["directories"] = [
        d
        for d in req["directories"]
        if os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK)
    ]
    version = output(os.path.expanduser(req["path"]), "--version")
    match = re.search(r"\b\d+(?:\.\d+)+[\w.-]*", version)
    result["version"] = match[0][:50] if match else None
    if "engines" in req:
        result["engines"] = {}
        for name, cli in req["engines"].items():
            if cli and (
                v := re.search(r"\b\d+(?:\.\d+)+[\w.-]*", output(cli, "--version"))
            ):
                result["engines"][name] = v[0][:50]
    missing = [
        name
        for key, name in (
            ("cpu", "CPU"),
            ("memory_used", "内存"),
            ("disk_used", "磁盘"),
        )
        if key not in result
    ]
    if missing:
        result["warning"] = "未能采集" + "、".join(missing) + "，请检查主机工具与权限"
    print(json.dumps(result))


if __name__ == "__main__":
    main()
