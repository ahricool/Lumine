"""No privileged operations or SSH. Use the actual Compose parser and mock the hosts."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import gateway, network

US = "100.64.1.2"
SG = "100.64.2.1"
PORT = "18311"


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setattr(network, "RULES", tmp_path / "sg.nft")
    return json.loads(
        subprocess.check_output(
            [
                "docker",
                "compose",
                "--env-file",
                ".env.example",
                "config",
                "--format",
                "json",
            ],
            cwd=Path(__file__).resolve().parents[1],
            env={
                **os.environ,
                "LUMINE_BIND_IP": US,
                "LUMINE_PORT": PORT,
                "LUMINE_SG_IP": SG,
                "POSTGRES_PASSWORD": "fixture",
            },
        )
    )


@pytest.fixture
def commands(monkeypatch):
    calls = Mock()
    monkeypatch.setattr(subprocess, "run", calls)
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda cmd, **kw: {
            "tailscale": US,
            "ss": b"",
            "ip": f"{US} dev tailscale0 src {SG}",
        }[cmd[0]],
    )
    return calls


def test_sg_deploy_order(config, commands):
    network.deploy(config)
    assert not network.RULES.exists()
    network.deploy(config, ["up"])
    assert [c.args[0][0] for c in commands.call_args_list] == [
        "systemctl",
        "nft",
        "ssh",
        "systemctl",
        "nft",
        "docker",
        "systemctl",
        "up",
        "ssh",
    ]
    before, after = [c for c in commands.call_args_list if c.args[0][0] == "ssh"]
    assert before.args[0][-4:] == ("check", US, PORT, SG)
    assert after.args[0][-4:] == ("apply", US, PORT, SG)
    assert "fixture" not in str(after)
    rules = network.RULES.read_text()
    assert f'iifname "tailscale0" ip saddr {SG} ip daddr {US} tcp dport {PORT}' in rules
    assert f"tcp dport {PORT} fib daddr type local counter drop" in rules
    assert f"ip daddr {US} tcp dport {PORT} counter drop" in rules
    commands.reset_mock()
    network.deploy(config, ["up"])
    assert "stop" not in str(commands.call_args_list)


@pytest.mark.parametrize("invalid", ["public", "same", "empty", "override", "extra"])
def test_no_publish_with_invalid_network(config, commands, invalid):
    network.RULES.write_text("active")
    ports = config["services"]["lumine"]["ports"]
    if invalid == "override":
        ports[0]["published"] = "8311"
    elif invalid == "extra":
        ports.append(ports[0])
    else:
        config["x-lumine-network"]["sg"] = {
            "public": "1.2.3.4",
            "same": US,
            "empty": "",
        }[invalid]
    with pytest.raises(SystemExit):
        network.deploy(config, ["up"])
    commands.assert_not_called()
    assert network.RULES.read_text() == "active"


def test_preflight_failure_preserves_existing_service(config, commands):
    commands.side_effect = [None, None, subprocess.CalledProcessError(1, "ssh")]
    with pytest.raises(subprocess.CalledProcessError):
        network.deploy(config)
    assert not network.RULES.exists()


def test_gateway_preserves_site_and_rolls_back_on_error(
    tmp_path, monkeypatch, commands
):
    site = tmp_path / "site"
    monkeypatch.setattr(gateway, "SITE", site)
    original = "  ssl_certificate example.crt;\n  proxy_pass http://100.64.1.1:8311;\n"
    site.write_text(original)
    gateway.sync("check", US, PORT, SG)
    assert site.read_text() == original
    commands.side_effect = [None, subprocess.CalledProcessError(1, "nginx")]
    with pytest.raises(subprocess.CalledProcessError):
        gateway.sync("apply", US, PORT, SG)
    assert site.read_text() == original
    commands.side_effect = None
    gateway.sync("apply", US, PORT, SG)
    assert site.read_text() == original.replace("100.64.1.1:8311", f"{US}:{PORT}")
    assert commands.call_args.args[0] == ["systemctl", "reload", "nginx"]
    commands.reset_mock()
    gateway.sync("apply", US, PORT, SG)
    assert commands.call_count == 1
    assert commands.call_args.args[0][-1] == f"http://{US}:{PORT}/api/health"


def test_busy_port_leaves_running_app_untouched(config, commands, monkeypatch):
    def output(cmd, **kwargs):
        return {
            "tailscale": US,
            "ss": "LISTEN 0 128 0.0.0.0:18311 0.0.0.0:*",
            "docker": f"{US}:8311",
        }[cmd[0]]

    monkeypatch.setattr(subprocess, "check_output", output)
    with pytest.raises(SystemExit, match="占用"):
        network.deploy(config, ["up"])
    assert "stop" not in str(commands.call_args_list)
    assert not network.RULES.exists()
