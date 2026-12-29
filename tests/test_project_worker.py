"""Exercise the actual IO policy; no model or SSH access is required."""

import asyncio
import shutil
import sys

import pytest


def test_directory_shorthand_on_worker(tmp_path, monkeypatch):
    from lumine.project_tools import ProjectError, validate

    root = tmp_path.resolve()
    home = root / "home"
    repo = home / "项目 A"
    repo.mkdir(parents=True)
    (home / "child").mkdir()
    (home / "link").symlink_to(home / "child")
    (home / ".ssh").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LUMINE_PROJECT_ROOTS", str(root))
    monkeypatch.chdir(root)
    for entry in ("~", ".", "~/child/.."):
        assert validate(entry, False) == validate(str(home), False)
    assert validate("..", False) == validate(str(root), False)
    for entry in (
        "~/项目 A",
        "./项目 A",
        "项目 A",
        "../home/项目 A",
        "~/child/../项目 A",
        str(home / "child/../项目 A"),
    ):
        assert validate(entry, True) == validate(str(repo), True)
    for entry in (
        "",
        "~other",
        "//",
        "../..",
        "~/link/..",
        "~/.ssh/..",
        "~/missing/..",
        "/..",
        "bad\npath",
    ):
        with pytest.raises(ProjectError):
            validate(entry, False)


def test_project_scope_and_replacement(tmp_path, monkeypatch):
    from lumine.project_tools import Project, ProjectError, validate

    root = tmp_path / "projects"
    repo = root / "repo"
    repo.mkdir(parents=True)
    sibling = tmp_path / "outside"
    sibling.mkdir()
    monkeypatch.setenv("LUMINE_PROJECT_ROOTS", str(root))
    (repo / "link").symlink_to(sibling)
    for p in ["/", "relative", str(root / ".."), str(sibling), str(repo / "link")]:
        with pytest.raises(ProjectError):
            validate(p, False)
    data = validate(str(repo), False)
    assert data["path"] == str(repo.resolve())
    repo.rename(root / "old")
    repo.mkdir()
    assert validate(str(repo), False) == data
    for identity in (data["identity"], "101:12345"):
        with Project(dict(data, identity=identity, write=False)) as project:
            assert asyncio.run(project.tool("list_files", {"path": "."})) == ("", True)
    repo.rmdir()
    with pytest.raises(ProjectError), Project(dict(data, write=False)):
        pytest.fail("missing directory accepted")
    repo.symlink_to(sibling)
    with pytest.raises(ProjectError), Project(dict(data, write=False)):
        pytest.fail("symlink accepted")


def test_tool_authorization(tmp_path):
    from lumine.project_tools import Project, validate

    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("private")
    (repo / "alias").symlink_to(outside)
    (repo / "jump").symlink_to(tmp_path)
    (repo / "hard").hardlink_to(outside)
    (repo / "README.md").write_text("old")
    (repo / ".lumine").mkdir()
    (repo / ".lumine" / "worker.json").write_text("private")
    data = validate(str(repo), False)

    async def check():
        for write in (False, True):
            with Project(dict(data, write=write)) as project:
                assert await project.tool("read_file", {"path": "README.md"}) == (
                    "old",
                    True,
                )
                for name in (
                    "alias",
                    "jump/outside",
                    "hard",
                    "../outside",
                    ".env",
                    ".ENV",
                    ".GIT/config",
                    ".lumine/worker.json",
                    ".lumine/identity",
                    str(outside),
                ):
                    assert not (await project.tool("read_file", {"path": name}))[1]
                    assert not (
                        await project.tool(
                            "write_file", {"path": name, "content": "oops"}
                        )
                    )[1]
                result = await project.tool(
                    "write_file", {"path": "README.md", "content": "new"}
                )
                assert result[1] is write
                assert (repo / "README.md").read_text() == ("new" if write else "old")
                assert outside.read_text() == "private"
                assert not (await project.tool("run_tests", {"command": "foo"}))[1]
                assert not (await project.tool([], {}))[1]
                assert not (await project.tool("read_file", {"path": []}))[1]

    asyncio.run(check())


@pytest.mark.skipif(
    sys.platform != "darwin" and not shutil.which("bwrap"), reason="No OS test sandbox"
)
def test_sandboxed_project_tests(tmp_path):
    from lumine.project_tools import Project, validate

    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("private")
    (repo / ".env").write_text("secret")
    (repo / "linked").symlink_to(outside)
    (repo / "linked2").hardlink_to(outside)
    (repo / "test_sample.py").write_text(
        "import unittest, pathlib\n"
        "class TestSample(unittest.TestCase):\n"
        "    def test_boundaries(self):\n"
        "        for name in ('.env','linked','linked2'):\n"
        "            with self.assertRaises(OSError):\n"
        "                pathlib.Path(name).read_text()\n"
        "        with self.assertRaises(OSError):\n"
        f"            pathlib.Path({str(outside)!r}).read_text()\n"
        "        with self.assertRaises(OSError):\n"
        "            pathlib.Path('touched').write_text('x')\n"
    )
    with Project(dict(validate(str(repo), True), write=True)) as project:
        result, ok = asyncio.run(project.tool("run_tests", {}))
        if "bwrap:" in result and "permitted" in result:
            pytest.skip("User namespaces unavailable on this Linux host")
        assert ok and "Ran 1 test" in result, result
    assert not (repo / "touched").exists()


def test_lock_across_processes_and_cancellation(tmp_path):
    """A write on another Worker cannot race this write, but readers still work."""
    import subprocess

    from lumine.project_tools import Project, validate

    cli = [
        sys.executable,
        "-I",
        "-c",
        (
            "import fcntl, os, sys; "
            "fd=os.open('.',os.O_RDONLY); fcntl.flock(fd,fcntl.LOCK_EX); "
            "print('locked',flush=True); sys.stdin.readline()"
        ),
    ]
    with subprocess.Popen(
        cli, cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:
        assert proc.stdout.readline() == b"locked\n"
        info = validate(str(tmp_path), True)

        async def check():
            with (
                Project(dict(info, write=False)) as reader,
                Project(dict(info, write=True)) as writer,
            ):
                await reader.lock()
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(writer.lock(), 0.2)
                proc.stdin.close()
                await asyncio.wait_for(writer.lock(), 5)

        try:
            asyncio.run(check())
        finally:
            proc.stdin.close()


@pytest.mark.parametrize("scenario", ["stop", "legacy", "lost", "write-stop"])
def test_codex_turn_delivery(tmp_path, monkeypatch, scenario):
    """Simulate an old app-server, a crash and cancellation before/after writing."""
    from pathlib import Path

    from lumine import project_codex
    from lumine.project_tools import ProjectError, validate

    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "README.md").write_text("original")
    cli = tmp_path / "codex"
    code = Path(__file__).with_name("chat_cli.py").read_text()
    if scenario == "legacy":
        code = code.replace(
            '"isolatedDynamicTools": True', '"isolatedDynamicTools": False'
        )
    if scenario == "lost":
        code = code.replace("body = answer(prompt)", "sys.exit(1)")
    cli.write_text(code)
    cli.chmod(0o700)
    processes = []
    spawn = project_codex.spawn

    async def record(*args):
        proc = await spawn(*args)
        processes.append(proc)
        return proc

    monkeypatch.setattr(project_codex, "spawn", record)

    async def check():
        stop = asyncio.Event()

        async def emit(kind, text):
            if scenario == "stop" or (scenario == "write-stop" and kind == "file"):
                stop.set()
                await asyncio.sleep(3)

        request = {
            "project": dict(validate(str(repo), True), write=True),
            "path": str(cli),
            "prompt": "LAB_WRITE",
            "timeout": 10,
        }
        expected = {
            "stop": project_codex.Stopped,
            "legacy": ProjectError,
            "lost": project_codex.Unconfirmed,
            "write-stop": project_codex.Unconfirmed,
        }
        with pytest.raises(expected[scenario]):
            await project_codex.execute(request, emit, stop)
        assert len(processes) == 2 and all(
            proc.returncode is not None for proc in processes
        )
        assert (repo / "README.md").read_text() == (
            "original!" if scenario == "write-stop" else "original"
        )

    asyncio.run(check())


@pytest.mark.parametrize("swap_root", [False, True])
def test_write_conflict_and_directory_swap(tmp_path, monkeypatch, swap_root):
    """A stale read or a renamed parent cannot redirect a pending edit."""
    from lumine import project_tools as tools

    repo = tmp_path / "repo"
    folder = repo / "sub"
    folder.mkdir(parents=True)
    file = folder / "README.md"
    data = tools.validate(str(repo), True)
    path = {"path": "sub/README.md"}

    async def check():
        with tools.Project(dict(data, write=True)) as project:
            await project.lock()
            assert (await project.tool("write_file", dict(path, content="first")))[1]
            assert await project.tool("read_file", path) == ("first", True)
            file.write_text("second")
            assert not (await project.tool("write_file", dict(path, content="third")))[
                1
            ]
            assert await project.tool("read_file", path) == ("second", True)
            assert (
                await project.tool(
                    "replace_text", dict(path, old="second", new="third")
                )
            )[1]
            assert file.read_text() == "third"
            assert await project.tool("read_file", path) == ("third", True)
            save = tools.save

            def swap(*args):
                (repo if swap_root else folder).rename(tmp_path / "moved")
                folder.mkdir(parents=True)
                file.write_text("outside")
                return save(*args)

            monkeypatch.setattr(tools, "save", swap)
            with pytest.raises(tools.ProjectError):
                await project.tool("write_file", dict(path, content="fourth"))
            moved = tmp_path / "moved"
            source = moved / "sub" if swap_root else moved
            assert (source / "README.md").read_text() == "third"
            assert file.read_text() == "outside"

    asyncio.run(check())


def test_cancel_during_spawn(monkeypatch):
    from lumine import project_tools as tools

    original = asyncio.create_subprocess_exec
    children = []

    async def check():
        spawned = asyncio.Event()
        release = asyncio.Event()

        async def delayed(*args, **kwargs):
            proc = await original(*args, **kwargs)
            children.append(proc)
            spawned.set()
            await release.wait()
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed)
        task = asyncio.create_task(
            tools.spawn_group(sys.executable, "-I", "-c", "import time; time.sleep(10)")
        )
        await spawned.wait()
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert children[0].returncode is not None

    asyncio.run(check())


def test_full_replacement_requires_a_complete_current_read(tmp_path):
    from lumine.project_tools import Project, validate

    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "notes.txt"
    target.write_text("saved by another session")
    path = {"path": target.name}

    async def check():
        with Project(dict(validate(str(repo), True), write=True)) as project:
            await project.lock()
            assert not (await project.tool("write_file", dict(path, content="new")))[1]
            assert target.read_text() == "saved by another session"
            target.write_text("a" * 48000 + "preserve the tail")
            assert (await project.tool("read_file", path))[1]
            assert not (await project.tool("write_file", dict(path, content="short")))[
                1
            ]
            assert (
                await project.tool(
                    "replace_text", dict(path, old="aaaaa" + "preserve", new="updated")
                )
            )[1]
            assert target.read_text().endswith("updated the tail")

    asyncio.run(check())


def test_directory_creation_checks_before_mkdir(tmp_path, monkeypatch):
    from lumine.project_tools import ProjectError, validate

    home = tmp_path.resolve() / "projects"
    home.mkdir()
    monkeypatch.setenv("LUMINE_PROJECT_ROOTS", str(home))
    monkeypatch.setenv("HOME", str(home))
    (home / "link").symlink_to(home)
    (home / "file").touch()
    for entry in (
        "~/link/new",
        "~/link/../projects/new",
        "../outside/sub",
        "wrong/../new",
        "file/new",
        "new/.codex",
        "new/.ssh",
        "new/.lumine",
    ):
        with pytest.raises(ProjectError):
            validate(entry, True, create_missing=True, probe=True)
    assert sorted(p.name for p in home.iterdir()) == ["file", "link"]
    assert not (home.parent / "outside").exists()
    with pytest.raises(ProjectError):
        validate("new", False, create_missing=True)
    result = validate("~/new/sub", True, create_missing=True, probe=True)
    assert result["empty"]
    (home / "new/sub/file").touch()
    assert not validate("new/sub", True, probe=True)["empty"]
