"""Run over SSH on SG. Keep the existing site's TLS and proxy settings."""

import re
import subprocess
import sys
from pathlib import Path

SITE = Path("/etc/nginx/sites-available/lumine.ahri.cool")


def sync(stage, bind, port, sg):
    route = subprocess.check_output(
        ["ip", "-4", "route", "get", bind], text=True
    ).split()
    if (
        route[route.index("dev") + 1] != "tailscale0"
        or route[route.index("src") + 1] != sg
    ):
        sys.exit("SG 到 US 的路由与 Tailscale 配置不符。")
    original = SITE.read_text()
    upstream = f"http://{bind}:{port}"
    updated, count = re.subn(
        r"(?m)^([ \t]*proxy_pass[ \t]+)http://[0-9.]+:[0-9]+;",
        rf"\g<1>{upstream};",
        original,
    )
    if count != 1:
        sys.exit("无法确定 Lumine 唯一的 proxy_pass。")
    if stage == "check":
        subprocess.run(["nginx", "-t"], check=True)
        return
    subprocess.run(
        [
            "curl",
            "--noproxy",
            "*",
            "-fsS",
            "--max-time",
            "10",
            "-o",
            "/dev/null",
            f"{upstream}/api/health",
        ],
        check=True,
    )
    if original == updated:
        return
    try:
        SITE.write_text(updated)
        subprocess.run(["nginx", "-t"], check=True)
        subprocess.run(["systemctl", "reload", "nginx"], check=True)
    except BaseException:
        SITE.write_text(original)
        raise


if __name__ == "__main__":
    sync(*sys.argv[1:])
