"""Run the signed-in host CLI over SSH, without a persistent host service."""

import asyncio
import json
import os
import shlex
from pathlib import Path

import asyncssh

from .transport import DeliveryUnknown, SSHTransport

COMMAND = "exec python3 -I -c " + shlex.quote(
    Path(__file__).with_name("codex_host.py").read_text()
)


class CodexSSH(SSHTransport):
    def __init__(self):
        try:
            limit = int(os.getenv("LUMINE_CODEX_CONCURRENCY") or "1")
        except ValueError:
            limit = 0
        self._slots = asyncio.Semaphore(limit) if limit > 0 else None
        self.host = os.getenv("LLM_CLI_SSH_HOST", "host.docker.internal")
        self.port = os.getenv("LLM_CLI_SSH_PORT", "22")
        self.username = os.getenv("LLM_CLI_SSH_USERNAME", "")
        self.password = os.getenv("LLM_CLI_SSH_PASSWORD", "")
        self.path = os.getenv("LLM_CLI_CODEX_PATH", "~/.local/bin/codex")
        self.host_key = os.getenv("LUMINE_SSH_HOST_KEY", "")
        self.private_key = os.getenv("LLM_CLI_SSH_PRIVATE_KEY", "")
        self.model = ""
        self.directory = ""
        self.identity = json.dumps(
            [self.host, self.port, self.username, self.path, self.host_key]
        )

    @property
    def config_error(self):
        if self._slots is None:
            return "请将 .env 中的 LUMINE_CODEX_CONCURRENCY 设置为正整数。"
        if not self.username.strip() or not (self.password or self.private_key):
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
            if self.private_key:
                asyncssh.import_private_key(self.private_key)
            asyncssh.import_public_key(self.host_key)
        except (ValueError, asyncssh.KeyImportError):
            return "请检查宿主机 SSH 公钥 LUMINE_SSH_HOST_KEY。"
        return None

    async def chat(self, prompt, schema):
        from .runtime import receipt

        payload = {
            "path": self.path,
            "prompt": prompt,
            "schema": schema,
            "timeout": getattr(self, "timeout", 180),
        }
        if self.model:
            payload["model"] = self.model
        if self.directory:
            payload["directory"] = self.directory
        try:
            async with self._slots, asyncio.timeout(payload["timeout"] + 15):
                record = receipt.get()
                if record and record.before_send:
                    await record.before_send()
                result = await self.invoke(COMMAND, payload)
        except asyncssh.HostKeyNotVerifiable:
            raise ValueError("宿主机 SSH 公钥不匹配，已停止连接。") from None
        except asyncssh.PermissionDenied:
            raise ValueError("SSH 登录失败，请检查用户名和密码。") from None
        except (asyncssh.Error, OSError, ValueError):
            raise DeliveryUnknown(
                "SSH 连接失败或请求超时，请检查宿主机远程登录。"
            ) from None
        if (
            result.exit_status is None
            or result.exit_status < 0
            or result.exit_status in (125, 130)
        ):
            raise DeliveryUnknown("SSH 会话中断，执行结果未知。")
        if result.exit_status == 124:
            raise DeliveryUnknown("Codex 请求超时。")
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
            raise DeliveryUnknown("Codex 返回格式异常。")
        model, provider, answer = response
        if not all(isinstance(v, str) and v.strip() for v in (model, provider)):
            raise ValueError("无法确认宿主机 Codex 使用的模型。")
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("Codex 没有返回有效内容。")
        return model, provider, answer.strip()
