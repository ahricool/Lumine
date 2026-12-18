"""Loopback-only adapter for the host's signed-in Codex CLI."""

import asyncio
import json
import os
import secrets
import shutil
import signal
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .engine import Policy
from .model import Review, codex_token_valid, output_schema

TIMEOUT = 180
# Keep login, locale and network settings, without forwarding application secrets.
CLI_ENV = {
    "HOME",
    "USER",
    "PATH",
    "CODEX_HOME",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
}
SCHEMAS = {"Review": Review, "Policy": Policy}


class Generation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str
    revision: str
    system: str = Field(max_length=2000)
    prompt: str = Field(max_length=65536)
    schema_name: Literal["Review", "Policy"] | None = None


@asynccontextmanager
async def lifespan(app):
    token = os.getenv("LUMINE_CODEX_TOKEN", "")
    if os.getenv("LUMINE_PROVIDER") != "codex" or not codex_token_valid(token):
        raise RuntimeError("请配置 LUMINE_PROVIDER=codex 和 LUMINE_CODEX_TOKEN。")
    if not shutil.which("codex"):
        raise RuntimeError("找不到宿主机 Codex CLI。")
    app.state.token = token
    app.state.model = os.getenv("LUMINE_CODEX_MODEL", "gpt-6.1-sol")
    app.state.revision = os.getenv("LUMINE_MODEL_REVISION", "")
    app.state.slots = asyncio.Semaphore(3)
    yield


app = FastAPI(lifespan=lifespan, openapi_url=None)


async def run_codex(data: Generation, request: Request) -> str:
    with TemporaryDirectory(prefix="lumine-") as work:
        args = [
            "codex",
            "exec",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "--no-subagents",
            "--model",
            data.model,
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
        if data.schema_name:
            schema = output_schema(SCHEMAS[data.schema_name])
            Path(work, "schema.json").write_text(json.dumps(schema))
            args.extend(["--output-schema", "schema.json"])
        prompt = f"只处理以下文本，不使用任何工具。{data.system}\n\n{data.prompt}"
        proc = await asyncio.create_subprocess_exec(
            *args,
            "-",
            cwd=work,
            start_new_session=True,
            env={k: v for k, v in os.environ.items() if k.upper() in CLI_ENV},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        done = asyncio.create_task(proc.communicate(prompt.encode()))
        try:
            async with asyncio.timeout(TIMEOUT):
                while not done.done():
                    await asyncio.wait([done], timeout=0.25)
                    if await request.is_disconnected():
                        raise HTTPException(499)
                await done
            if proc.returncode:
                raise HTTPException(502)
            answer = Path(work, "answer.txt").read_text().strip()
            if not answer:
                raise HTTPException(502)
            return answer
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            await asyncio.gather(done, return_exceptions=True)


@app.post("/generate")
async def generate(request: Request):
    auth = request.headers.get("authorization", "")
    if not secrets.compare_digest(auth.encode(), f"Bearer {app.state.token}".encode()):
        raise HTTPException(401)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 512 * 1024:
            raise HTTPException(413)
        body.extend(chunk)
    try:
        data = Generation.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422) from None
    if data.model != app.state.model or data.revision != app.state.revision:
        raise HTTPException(409)
    if app.state.slots.locked():
        raise HTTPException(429)
    async with app.state.slots:
        try:
            return {"text": await run_codex(data, request)}
        except TimeoutError:
            raise HTTPException(504) from None
        except (OSError, UnicodeError):
            raise HTTPException(502) from None
