"""Run the signed-in host CLI over SSH, without a persistent host service."""

import asyncio
import json
import os
import shlex
from pathlib import Path

import asyncssh

COMMAND = "exec python3 -I -c " + shlex.quote(
    Path(__file__).with_name("codex_host.py").read_text()
)


class CodexSSH:
    def __init__(self):
        self.host = os.getenv("LLM_CLI_SSH_HOST", "host.docker.internal")
        self.port = os.getenv("LLM_CLI_SSH_PORT", "22")
        self.username = os.getenv("LLM_CLI_SSH_USERNAME", "")
        self.password = os.getenv("LLM_CLI_SSH_PASSWORD", "")
        self.path = os.getenv("LLM_CLI_CODEX_PATH", "~/.local/bin/codex")
        self.host_key = os.getenv("LUMINE_SSH_HOST_KEY", "")
        self.identity = json.dumps(
            [self.host, self.port, self.username, self.path, self.host_key]
        )

    @property
    def config_error(self):
        if not self.username.strip() or not self.password:
            return "请在 .env 中填写 LLM_CLI_SSH_USERNAME 和 LLM_CLI_SSH_PASSWORD。"
        if (
            not self.host
            or len(self.port) > 5
            or not self.port.isdecimal()
            or not 1 <= int(self.port) <= 65535
        ):
            return "请检查 SSH 主机和端口。"
        if not self.path.startswith(("/", "~/")):
            return "请检查 LLM_CLI_CODEX_PATH。"
        try:
            asyncssh.import_public_key(self.host_key)
        except (ValueError, asyncssh.KeyImportError):
            return "请检查宿主机 SSH 公钥 LUMINE_SSH_HOST_KEY。"
        return None

    async def chat(self, prompt, schema):
        payload = {
            "path": self.path,
            "prompt": prompt,
            "schema": schema,
        }
        try:
            async with (
                asyncio.timeout(195),
                asyncssh.connect(
                    self.host,
                    int(self.port),
                    username=self.username,
                    password=self.password,
                    known_hosts=([asyncssh.import_public_key(self.host_key)], [], []),
                    client_keys=None,
                    agent_path=None,
                    config=None,
                    connect_timeout=12,
                ) as conn,
                conn.create_process(COMMAND, stderr=asyncssh.DEVNULL) as proc,
            ):
                proc.stdin.write(json.dumps(payload) + "\n")
                result = await proc.wait()
        except asyncssh.HostKeyNotVerifiable:
            raise ValueError("宿主机 SSH 公钥不匹配，已停止连接。") from None
        except asyncssh.PermissionDenied:
            raise ValueError("SSH 登录失败，请检查用户名和密码。") from None
        except (asyncssh.Error, OSError, ValueError):
            raise ValueError("SSH 连接失败或请求超时，请检查宿主机远程登录。") from None
        if result.exit_status == 124:
            raise ValueError("Codex 请求超时。")
        if result.exit_status == 65:
            raise ValueError("无法确认宿主机 Codex 使用的模型，请检查 CLI 版本。")
        if result.exit_status != 0:
            raise ValueError(
                "Codex 执行失败，请检查宿主机 Python、CLI 路径及登录状态。"
            )
        try:
            response = json.loads(result.stdout)
        except ValueError:
            response = None
        if not isinstance(response, list) or len(response) != 3:
            raise ValueError("Codex 返回格式异常。")
        model, provider, answer = response
        if not all(isinstance(v, str) and v.strip() for v in (model, provider)):
            raise ValueError("无法确认宿主机 Codex 使用的模型。")
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("Codex 没有返回有效内容。")
        return model, provider, answer.strip()
