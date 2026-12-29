"""Exercise the actual IO policy; no model or SSH access is required."""

import asyncio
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
            project.check()
    repo.rmdir()
    with pytest.raises(ProjectError), Project(dict(data, write=False)):
        pytest.fail("missing directory accepted")
    repo.symlink_to(sibling)
    with pytest.raises(ProjectError), Project(dict(data, write=False)):
        pytest.fail("symlink accepted")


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
