"""Apply the Compose listener and the optional SG-only route together on US."""

import ipaddress
import json
import subprocess
import sys
from pathlib import Path

RULES = Path("/etc/lumine/sg-only.nft")
TAILNET = ipaddress.ip_network("100.64.0.0/10")


def rules(bind, port, sg):
    return f"""destroy table inet lumine_sg_only
table inet lumine_sg_only {{
    chain ingress_{port} {{
        type filter hook prerouting priority -110; policy accept;
        iifname "tailscale0" ip saddr {sg} ip daddr {bind} tcp dport {port} counter accept
        tcp dport {port} fib daddr type local counter drop
    }}
    chain local_{port} {{
        type filter hook output priority -110; policy accept;
        ip daddr {bind} tcp dport {port} counter drop
    }}
}}
"""


def run(*args, **kwargs):
    subprocess.run(args, check=True, text=True, **kwargs)


def gateway(stage, bind, port, sg):
    # Only the deployment code and validated endpoints cross the SSH connection.
    run(
        "ssh",
        "-4",
        "-B",
        "tailscale0",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=10",
        f"root@{sg}",
        "python3",
        "-",
        stage,
        bind,
        port,
        sg,
        input=Path(__file__).with_name("gateway.py").read_text(),
    )


def deploy(config, up=None):
    network = config["x-lumine-network"]
    bind, port, sg = network["bind"], network["port"], network["sg"]
    if not sg:
        if RULES.exists():
            sys.exit("已有 SG 访问规则，请先设置 LUMINE_SG_IP。")
        if up:
            run(*up)
        return

    if (
        bind == sg
        or any(ipaddress.IPv4Address(ip) not in TAILNET for ip in (bind, sg))
        or not port.isdecimal()
        or not 1 <= int(port) <= 65535
    ):
        sys.exit("请配置不同的 US / SG Tailscale IPv4 和有效端口。")
    ports = config["services"]["lumine"]["ports"]
    if len(ports) != 1 or (
        ports[0].get("host_ip"),
        ports[0]["published"],
        ports[0]["target"],
        ports[0]["protocol"],
    ) != (bind, port, 8000, "tcp"):
        sys.exit("Compose 发布端口与 .env 不匹配，请检查 compose.override.yaml。")
    if bind != subprocess.check_output(["tailscale", "ip", "-4"], text=True).strip():
        sys.exit("LUMINE_BIND_IP 必须是本机 Tailscale IPv4。")

    run("systemctl", "is-enabled", "--quiet", "lumine-sg-only")
    desired = rules(bind, port, sg)
    run("nft", "-c", "-f", "-", input=desired)
    changed = not RULES.exists() or RULES.read_text() != desired
    if changed and subprocess.check_output(["ss", "-Hlnt", "sport", "=", f":{port}"]):
        current = subprocess.check_output(
            ["docker", "compose", "port", "lumine", "8000"], text=True
        )
        if current.strip() != f"{bind}:{port}":
            sys.exit("监听端口已占用，未修改防火墙。")
    if not up:
        gateway("check", bind, port, sg)
        return
    if changed:
        # Never remove protection from a still-published old port.
        run("docker", "compose", "stop", "lumine")
        pending = RULES.with_suffix(".new")
        pending.write_text(desired)
        pending.replace(RULES)
    run("systemctl", "reload-or-restart", "lumine-sg-only")
    run(*up)
    gateway("apply", bind, port, sg)


if __name__ == "__main__":
    config = json.loads(
        subprocess.check_output(["docker", "compose", "config", "--format", "json"])
    )
    deploy(config, sys.argv[1:])
