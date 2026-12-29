"""Worker directory validation and CLI process management."""

import asyncio
import fcntl
import hashlib
import os
import signal
import sys
from contextlib import contextmanager, suppress
from pathlib import Path


class ProjectError(Exception):
    """A fixed, user-visible failure reason (never include host exception text)."""


DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
PRIVATE = {
    ".git",
    ".ssh",
    ".codex",
    ".claude",
    ".claude.json",
    ".gemini",
    ".aws",
    ".gnupg",
    ".lumine",
}


class MissingDirectory(ProjectError):
    def __init__(self, path):
        super().__init__("目录不存在或不可访问，请检查路径和权限")
        self.path = str(path)


def validate(path, write, *, create_missing=False, probe=False):
    if (
        not isinstance(path, str)
        or not path.strip()
        or not isinstance(write, bool)
        or any(ord(c) < 32 for c in path)
        or path.startswith("//")
    ):
        raise ProjectError("请填写有效的项目目录路径")
    try:
        source = Path(path)
        if path.startswith("~"):
            if source.parts[0] != "~":
                raise ProjectError("请使用当前 Worker 账号的 ~ 或填写绝对路径")
            source = source.relative_to("~")
        if not source.is_absolute():
            source = Path.home() / source
        if not source.is_absolute():
            raise ProjectError("无法确定 Worker 主目录，请填写绝对路径")
        # Darwin publishes /tmp and /var as system aliases to /private.
        if sys.platform == "darwin" and source.parts[1:2] in (("tmp",), ("var",)):
            source = Path("/private", *source.parts[1:])
        if any(protected(part) for part in source.parts):
            raise ProjectError("禁止登记私密配置目录")
        real = source.resolve(strict=not (probe or create_missing))
        if real == Path("/") or Path(os.path.normpath(source)) != real:
            raise ProjectError("请直接登记项目真实路径，禁止根目录与符号链接")
        scope = os.environ.get("LUMINE_PROJECT_ROOTS", "")
        if scope and not any(
            real.is_relative_to(Path(r).resolve(strict=True))
            for r in scope.split(os.pathsep)
            if r.startswith("/")
        ):
            raise ProjectError("目录超出 Worker 管理员授权范围")
        if len(str(real)) > 1024 or len(os.fsencode(real)) > 2000:
            raise ProjectError("项目目录路径过长")
        # Walk original components before simplifying "..". Only a missing suffix
        # may be created, never during revalidation or Agent startup.
        with descend_root(source, create=create_missing and write, probe=probe) as fd:
            if fd is None:
                raise MissingDirectory(real)
            access = os.R_OK | os.X_OK | (os.W_OK if write else 0)
            if not os.access(real, access):
                raise ProjectError("项目目录不可访问，请检查读写权限")
            if sys.platform == "darwin":
                # APFS accepts case aliases. Use the actual spelling of the path.
                canonical = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
                real = Path(os.fsdecode(canonical.split(b"\0", 1)[0]))
            # Protocol 2 and older controllers expect a short, unique identity.
            status = {}
            if probe:
                with os.scandir(fd) as entries:
                    status["empty"] = next(entries, None) is None
            return {
                **status,
                "path": str(real),
                "identity": hashlib.sha256(os.fsencode(real)).hexdigest(),
            }
    except (ValueError, RuntimeError, OSError) as exc:
        raise ProjectError("目录不存在或不可访问，请检查路径和权限") from exc


@contextmanager
def descend(fd, components, *, create=False, probe=False):
    parent = os.dup(fd)
    try:
        for index, part in enumerate(components):
            try:
                child = os.open(part, DIRECTORY, dir_fd=parent)
            except FileNotFoundError:
                if ".." in components[index:]:
                    raise ProjectError("请确认 .. 之前的目录已存在") from None
                if probe and not create:
                    yield None
                    return
                if not create:
                    raise
                with suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=parent)
                child = os.open(part, DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        yield parent
    finally:
        os.close(parent)


def protected(part):
    part = part.casefold()
    return (
        part in PRIVATE
        or part.startswith((".env", ".lumine-"))
        or part in (".netrc", ".npmrc", ".pypirc", ".worker.log")
    )


class Project:
    def __init__(self, target):
        self.write = target["write"]
        self.root = target["path"]

    def check(self):
        if validate(self.root, self.write)["path"] != self.root:
            raise ProjectError("项目路径已改变，请检查工作目录")

    def __enter__(self):
        self.check()
        try:
            with descend_root(self.root) as root:
                self.fd = os.dup(root)
        except OSError as exc:
            raise ProjectError("无法打开项目目录") from exc
        return self

    def __exit__(self, *args):
        os.close(self.fd)


@contextmanager
def descend_root(path, *, create=False, probe=False):
    fd = os.open("/", DIRECTORY)
    try:
        with descend(fd, Path(path).parts[1:], create=create, probe=probe) as root:
            yield root
    finally:
        os.close(fd)


async def spawn_group(*args, **options):
    # Cancelling midway through subprocess creation must not lose the PID.
    creating = asyncio.create_task(
        asyncio.create_subprocess_exec(*args, **options, start_new_session=True)
    )
    try:
        return await asyncio.shield(creating)
    except asyncio.CancelledError:
        proc = await creating
        await terminate(proc)
        raise


async def terminate(proc):
    if proc.returncode is None:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    # A paused pipe can keep asyncio's wait() pending even after SIGKILL.
    if proc.stdout is not None:
        while await proc.stdout.read(65536):
            pass
    await proc.wait()
