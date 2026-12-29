"""Worker-only capability broker. No model-supplied shell, flags or absolute paths."""

import asyncio
import fcntl
import hashlib
import os
import secrets
import shutil
import signal
import stat
import sys
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path


class ProjectError(Exception):
    """A fixed, user-visible failure reason (never include host exception text)."""


DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_FILE = 2 * 1024 * 1024
TOOL_OUTPUT_LIMIT = 48000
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


def tool_specs(write):
    def spec(name, description, *args):
        return {
            "type": "function",
            "name": name,
            "description": description,
            "inputSchema": {
                "type": "object",
                "properties": {k: {"type": "string"} for k in args},
                "required": list(args),
                "additionalProperties": False,
            },
        }

    tools = [
        spec("list_files", "List one project directory. Use . for the root.", "path"),
        spec("read_file", "Read a UTF-8 project file by relative path.", "path"),
    ]
    if write:
        tools.extend(
            [
                spec(
                    "write_file",
                    "Create a file or replace a fully read file. For truncated reads use replace_text.",
                    "path",
                    "content",
                ),
                spec(
                    "replace_text",
                    "Replace a unique literal in an existing project file.",
                    "path",
                    "old",
                    "new",
                ),
                spec(
                    "run_tests",
                    "Run Python unittest discovery in a read-only OS sandbox without network.",
                ),
            ]
        )
    return tools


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


def version(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def file_version(parent, name):
    try:
        return version(os.stat(name, dir_fd=parent, follow_symlinks=False))
    except FileNotFoundError:
        return None


def read_file(parent, name):
    expected = file_version(parent, name)
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as source:
        if version(os.fstat(fd)) != expected:
            raise ValueError
        body = source.read(MAX_FILE)
        if version(os.fstat(fd)) != expected:
            raise ValueError
        return body


def save(parent, name, content, expected, verify):
    if not isinstance(content, str) or len(content.encode()) > MAX_FILE:
        raise ValueError
    mode = 0o600
    if expected:
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if version(before) != expected or not os.access(name, os.W_OK, dir_fd=parent):
            raise ValueError
        mode = before.st_mode & 0o777
    tmp = ".lumine-" + secrets.token_hex(16)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(content.encode())
            os.fchmod(output.fileno(), mode)
        # Recheck the pinned parent and file just before publishing. A new file
        # must never replace a file concurrently created by a local editor.
        verify()
        if expected is None:
            os.link(
                tmp, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False
            )
        else:
            if file_version(parent, name) != expected:
                raise ValueError
            os.replace(tmp, name, src_dir_fd=parent, dst_dir_fd=parent)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=parent)


class Project:
    def __init__(self, target):
        self.write = target["write"]
        self.root = target["path"]
        self.observed = {}
        self.specs = tool_specs(self.write)
        self.fields = {s["name"]: set(s["inputSchema"]["required"]) for s in self.specs}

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

    async def lock(self):
        # The directory itself is the lock inode, including across Worker processes.
        if self.write:
            while True:
                try:
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(0.1)
            self.check()

    def __exit__(self, *args):
        os.close(self.fd)

    async def tool(self, name, args):
        self.check()
        if (
            not isinstance(name, str)
            or name not in self.fields
            or not isinstance(args, dict)
            or args.keys() != self.fields[name]
            or not all(isinstance(v, str) for v in args.values())
        ):
            return "未授权的工具或参数不合法", False
        if name == "run_tests":
            return await stage_tests(self.fd)
        try:
            parts = Path(args["path"]).parts
            if any(
                x == ".." or x.startswith("/") or protected(x) or "\0" in x
                for x in parts
            ):
                raise ValueError
            if name == "list_files":
                with descend(self.fd, parts) as folder:
                    names = sorted(n for n in os.listdir(folder) if not protected(n))
                    return "\n".join(names[:1000]), True
            if not parts:
                raise ValueError
            with descend(self.fd, parts[:-1]) as parent:
                leaf = parts[-1]

                def verify():
                    self.check()
                    # Resolve the parent from the live path, even if the open
                    # project was moved while this file operation was in flight.
                    with descend_root(Path(self.root).joinpath(*parts[:-1])) as current:
                        if not os.path.samestat(os.fstat(current), os.fstat(parent)):
                            raise ProjectError("文件所在目录已变化，请核对工作区")

                expected = file_version(parent, leaf)
                if name == "read_file":
                    body = read_file(parent, leaf).decode()
                    verify()
                    self.observed[parts] = (expected, len(body) <= TOOL_OUTPUT_LIMIT)
                    return body, True
                observed = self.observed.get(parts)
                if observed and observed[0] != expected:
                    return "文件在读取后已变化，请重新读取并保留已有修改", False
                if name == "replace_text":
                    source = read_file(parent, leaf).decode()
                    if not args["old"] or source.count(args["old"]) != 1:
                        return "需要唯一匹配的原文", False
                    new = source.replace(args["old"], args["new"], 1)
                else:
                    if expected is not None and not (observed and observed[1]):
                        return (
                            "覆盖已有文件前请先完整读取，读取被截断时请用 replace_text 局部修改",
                            False,
                        )
                    new = args["content"]
                save(parent, leaf, new, expected, verify)
                self.observed.pop(parts, None)
                return "已写入", True
        except (TypeError, ValueError, OSError):
            return "文件不可用，检查相对路径、权限、符号链接或文件大小", False


@contextmanager
def descend_root(path, *, create=False, probe=False):
    fd = os.open("/", DIRECTORY)
    try:
        with descend(fd, Path(path).parts[1:], create=create, probe=probe) as root:
            yield root
    finally:
        os.close(fd)


async def stage_tests(root_fd):
    """Offer tests only the same regular files as project tools, never user secrets or links."""
    excluded = {".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}
    try:
        with tempfile.TemporaryDirectory(prefix="lumine-tests-") as tmp:
            target = Path(tmp).resolve()
            size = count = 0
            for folder, children, files, fd in os.fwalk(".", dir_fd=root_fd):
                if len(Path(folder).parts) > 48:
                    return "测试目录嵌套过深", False
                children[:] = [
                    item
                    for item in children
                    if not protected(item)
                    and item not in excluded
                    and not item.startswith(("lumine-tests-", "lumine-project-"))
                ]
                dest = target / folder
                dest.mkdir(exist_ok=True)
                for name in files:
                    if protected(name):
                        continue
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        continue
                    count += 1
                    size += info.st_size
                    if (
                        size > 64 * 1024 * 1024
                        or count > 10000
                        or info.st_size > MAX_FILE
                    ):
                        return (
                            "测试快照超限（最多 10000 个文件，共 64 MiB，单文件 2 MiB）",
                            False,
                        )
                    (dest / name).write_bytes(read_file(fd, name))
                    if not count % 25:
                        await asyncio.sleep(0)
            return await run_tests(str(target))
    except (OSError, ValueError):
        return "无法安全复制测试快照，请检查项目文件权限或大小", False


def sandbox_command(root):
    python = str(Path(sys.executable).resolve())
    test = [python, "-I", "-B", "-m", "unittest", "discover"]
    if sys.platform == "darwin":
        profile = """
        (version 1)
        (deny default)
        (allow file-read-metadata sysctl-read)
        (allow process-exec (subpath (param "PYTHON")))
        (allow file-read* file-map-executable (literal "/") (subpath "/System")
          (subpath "/usr/lib") (subpath "/usr/share") (subpath (param "PYTHON"))
          (literal "/dev/null") (subpath (param "PROJECT")))
        """
        return [
            "/usr/bin/sandbox-exec",
            "-D",
            f"PROJECT={root}",
            "-D",
            f"PYTHON={Path(sys.base_prefix).resolve()}",
            "-p",
            profile,
            *test,
        ]
    if sys.platform == "linux" and shutil.which("bwrap"):
        cmd = [
            "bwrap",
            "--die-with-parent",
            "--unshare-all",
            "--new-session",
            "--dev",
            "/dev",
        ]
        for folder in [
            "/usr",
            "/bin",
            "/lib",
            "/lib64",
            str(Path(sys.base_prefix).resolve()),
        ]:
            if os.path.isdir(folder) and folder not in cmd and folder != "/":
                cmd.extend(["--ro-bind", folder, folder])
        return [*cmd, "--ro-bind", root, "/project", "--chdir", "/project", *test]
    raise OSError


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


async def run_tests(root):
    try:
        proc = await spawn_group(
            *sandbox_command(root),
            cwd=root,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
    except OSError:
        return "测试隔离不可用，需要 macOS sandbox-exec 或 Linux bwrap", False
    try:
        async with asyncio.timeout(60):
            output = bytearray()
            while chunk := await proc.stdout.read(65536):
                output.extend(chunk)
                if len(output) > 256000:
                    return "测试输出超限", False
            code = await proc.wait()
        return f"exit {code}\n" + output.decode(errors="replace"), code == 0
    except TimeoutError:
        return "测试超时", False
    finally:
        await terminate(proc)
