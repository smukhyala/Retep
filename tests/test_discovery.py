import os
import subprocess
from pathlib import Path

import pytest

from conftest import git, make_project, make_repo
from retep.config import Config
from retep.discovery import SKIP_DIRS, discover, project_for
from retep.models import Checkout


@pytest.fixture
def root(tmp_path):
    folder = tmp_path.resolve() / "projects"
    folder.mkdir()
    return folder


def write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def add_worktree(repo: Path, path: Path) -> Path:
    git(repo, "worktree", "add", "--quiet", "-b", "branch-" + path.name, str(path))
    return path


def scan(root: Path, sessions=None, **settings) -> list:
    config = Config(roots=[root], exclude=settings.get("exclude", []))
    config.extra = settings.get("extra", [])
    if sessions is None:
        sessions = []
    return discover(config, sessions)


def paths_of(result) -> list:
    found = []
    for project in result:
        found.append(project.path)
    return sorted(found)


def test_worktrees_collapse_into_one_project(root):
    repo = make_repo(root / "app")
    add_worktree(repo, root / "app-one")
    add_worktree(repo, root / "app-two")
    add_worktree(repo, repo / ".worktrees" / "three")

    result = scan(root)

    assert len(result) == 1 and len(result[0].checkouts) == 4
    assert result[0].path == repo
    assert result[0].kind == "git"
    assert result[0].local_key == str(repo / ".git")
    mains = []
    for checkout in result[0].checkouts:
        if checkout.is_main:
            mains.append(checkout.path)
    assert mains == [repo]


def test_hundreds_of_worktrees_need_no_git_calls(root, monkeypatch):
    repo = make_repo(root / "app")
    for number in range(200):
        gitdir = repo / ".git" / "worktrees" / f"w{number}"
        write(gitdir / "HEAD", "ref: refs/heads/main\n")
        write(gitdir / "commondir", "../..\n")
        write(root / f"w{number}" / ".git", f"gitdir: {gitdir}\n")

    def forbidden(*args, **kwargs):
        raise AssertionError("discovery started a process")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)

    result = scan(root)

    assert len(result) == 1 and len(result[0].checkouts) == 201


def test_main_checkout_outside_the_root_is_the_project_path(root):
    repo = make_repo(root.parent / "elsewhere" / "app")
    tree = add_worktree(repo, root / "app-one")

    result = scan(root)

    assert paths_of(result) == [repo]
    assert result[0].checkouts[0] == Checkout(repo, True, result[0].checkouts[0].last_active)
    assert result[0].checkouts[1].path == tree


def test_excluded_main_checkout_hides_its_worktrees(root):
    repo = make_repo(root / "old" / "app")
    add_worktree(repo, root / "app-one")

    assert scan(root, exclude=[root / "old"]) == []


def test_bare_repository_worktrees_are_one_project(root):
    seed = make_repo(root.parent / "seed")
    bare = root.parent / "bare.git"
    git(seed, "clone", "--quiet", "--bare", str(seed), str(bare))
    first = add_worktree(bare, root / "a")
    add_worktree(bare, root / "b")

    result = scan(root)

    assert paths_of(result) == [first]
    assert result[0].local_key == str(bare)
    assert len(result[0].checkouts) == 2
    assert not result[0].checkouts[0].is_main


def test_last_active_is_the_newest_of_the_git_files(root):
    repo = make_repo(root / "app")
    tree = add_worktree(repo, root / "app-one")
    gitdir = repo / ".git" / "worktrees" / "app-one"
    for folder, newest in [(repo / ".git", 2000), (gitdir, 3000)]:
        for name in ["HEAD", "index", "logs/HEAD"]:
            os.utime(folder / name, (1000, 1000))
        os.utime(folder / "logs" / "HEAD", (newest, newest))

    times = {}
    for checkout in scan(root)[0].checkouts:
        times[checkout.path] = checkout.last_active

    assert times == {repo: 2000, tree: 3000}


def test_remote_hint_is_read_without_credentials(root):
    repo = make_repo(root / "app")
    git(repo, "remote", "add", "origin", "https://user:hunter2@example.com/a/app.git")

    assert scan(root)[0].remote_hint == "https://example.com/a/app.git"


def test_folder_inside_an_outer_repository_is_kind_folder(tmp_path):
    home = make_repo(tmp_path.resolve() / "home")
    write(home / "projects" / "Notes" / "README.md")

    result = scan(home / "projects")

    assert len(result) == 1
    assert result[0].kind == "folder"
    assert result[0].local_key == str(home / "projects" / "Notes")
    assert result[0].checkouts[0].is_main


def test_worktree_of_the_home_repository_is_not_a_repository(root):
    home = make_repo(Path.home().resolve())
    tree = add_worktree(home, root / "notes")

    result = scan(root)

    assert paths_of(result) == [tree]
    assert result[0].kind == "folder"


def test_unmarked_container_is_not_a_project(root):
    repo = make_repo(root / "group" / "app")

    assert paths_of(scan(root)) == [repo]


def test_marked_container_and_its_repo_are_both_projects(root):
    write(root / "group" / "AGENTS.md")
    repo = make_repo(root / "group" / "app")

    assert paths_of(scan(root)) == [root / "group", repo]


def test_marked_folder_inside_a_project_is_not_separate(root):
    write(root / "site" / "package.json")
    write(root / "site" / "docs" / "README.md")
    repo = make_repo(root / "app")
    write(repo / "web" / "package.json")

    assert paths_of(scan(root)) == [repo, root / "site"]


def test_root_is_never_a_project(root):
    make_repo(root)
    write(root / "Notes" / "README.md")

    assert paths_of(scan(root)) == [root / "Notes"]


def test_session_folder_without_marker_is_a_project(root):
    folder = root / "scratch"
    write(folder / "src" / "a.py")

    assert scan(root) == []
    result = scan(root, [folder / "src", folder])

    assert paths_of(result) == [folder]
    assert result[0].kind == "folder"


def test_session_folder_holding_projects_is_not_a_project(root):
    repo = make_repo(root / "group" / "app")

    assert paths_of(scan(root, [root / "group", repo / ".git", root])) == [repo]


def test_session_folder_must_be_under_a_root_and_not_excluded(root):
    outside = write(root.parent / "outside" / "a").parent
    excluded = write(root / "old" / "a").parent
    dependency = write(root / "x" / "node_modules" / "a").parent
    sessions = [outside, excluded, dependency, root / "gone"]

    assert scan(root, sessions, exclude=[root / "old"]) == []


def test_session_folder_that_is_a_nested_root_is_not_a_project(root):
    inner = root / "inner"
    inner.mkdir()
    config = Config(roots=[root, inner], exclude=[])
    assert discover(config, [inner]) == []


def test_session_folder_finds_a_repository_beyond_the_depth_limit(root):
    repo = make_repo(root.joinpath(*"abcdefgh") / "app")

    assert scan(root) == []
    assert paths_of(scan(root, [repo])) == [repo]


def test_depth_is_limited_to_seven(root):
    write(root.joinpath(*"abcdefg") / "README.md")
    write(root.joinpath(*"hijklmno") / "README.md")

    assert paths_of(scan(root)) == [root.joinpath(*"abcdefg")]


def test_excluded_and_dependency_folders_are_skipped(root):
    write(root / "old" / "app" / "README.md")
    for name in SKIP_DIRS - {".git"}:
        make_repo(root / "group" / name / "dep", commit=False)

    assert scan(root, exclude=[root / "old"]) == []


def test_symlinks_are_not_followed(root):
    repo = make_repo(root.parent / "elsewhere")
    (root / "link").symlink_to(repo)

    assert scan(root) == []


def test_nested_repository_is_its_own_project(root):
    outer = make_repo(root / "outer")
    inner = make_repo(outer / "vendor" / "inner")

    result = scan(root)

    assert paths_of(result) == [outer, inner]
    assert result[0].local_key != result[1].local_key


def test_submodule_reached_by_a_worktree_has_its_main_checkout(root):
    source = make_repo(root.parent / "source")
    outer = make_repo(root.parent / "outer")
    git(outer, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(source), "sub")
    tree = add_worktree(outer / "sub", root / "sub-tree")

    result = scan(root)

    assert paths_of(result) == [outer / "sub"]
    assert result[0].checkouts[1].path == tree


def test_extra_paths_are_always_projects(root):
    plain = write(root.parent / "outside" / "plain" / "a").parent
    repo = make_repo(root.parent / "outside" / "app")
    inside = write(root / "site" / "package.json").parent
    child = write(inside / "part" / "a").parent

    result = scan(root, extra=[plain, repo, child, root, root.parent / "gone"])

    assert paths_of(result) == sorted([plain, repo, inside, child, root])


def test_project_for_prefers_deepest_checkout(tmp_path):
    base = tmp_path.resolve()
    outer = make_project(base / "outer", project_id="outer")
    nested = Checkout(path=base / "outer" / "vendor" / "tree", is_main=False, last_active=0)
    inner = make_project(base / "inner", project_id="inner")
    inner.checkouts.append(nested)
    projects = [outer, inner]

    assert project_for(nested.path / "src", projects) is inner
    assert project_for(nested.path, projects) is inner
    assert project_for(base / "outer" / "src", projects) is outer
    assert project_for(base / "outer-other", projects) is None


def test_broken_git_file_does_not_stop_discovery(root):
    write(root / "garbage" / ".git", "nonsense")
    write(root / "dangling" / ".git", "gitdir: /nowhere/.git/worktrees/x\n")
    write(root / "nul" / ".git", "gitdir: a\0b\n")
    (root / "binary").mkdir()
    (root / "binary" / ".git").write_bytes(b"\xff\xfe")
    (root / "empty" / ".git").mkdir(parents=True)
    repo = make_repo(root / "app")

    assert paths_of(scan(root)) == [repo]


def test_unreadable_folder_and_missing_root_are_ignored(root):
    repo = make_repo(root / "app")
    locked = root / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        config = Config(roots=[root, root / "gone"], exclude=[])
        assert paths_of(discover(config, [])) == [repo]
    finally:
        locked.chmod(0o700)


def test_overlapping_roots_report_each_project_once(root):
    write(root / "group" / "README.md")
    repo = make_repo(root / "group" / "app")

    result = discover(Config(roots=[root / "group", root], exclude=[]), [])

    assert paths_of(result) == [repo]


@pytest.fixture
def locked(root):
    """A folder under the root that may not be entered, holding one child."""
    folder = root / "locked"
    (folder / "child").mkdir(parents=True)
    folder.chmod(0)
    yield folder
    folder.chmod(0o700)


def test_unreadable_session_folder_does_not_stop_discovery(root, locked):
    repo = make_repo(root / "app")

    assert paths_of(scan(root, [locked / "child"])) == [repo]


def test_unreadable_extra_path_does_not_stop_discovery(root, locked):
    repo = make_repo(root / "app")

    assert paths_of(scan(root, extra=[locked / "child"])) == [repo]


def test_paths_with_a_nul_byte_are_ignored(root):
    repo = make_repo(root / "app")
    bad = root / "a\0b"

    config = Config(roots=[root, bad], exclude=[bad])
    config.extra = [bad]

    assert paths_of(discover(config, [bad])) == [repo]


@pytest.mark.parametrize("mode_target", ["parent", "main"])
def test_unreadable_main_checkout_does_not_stop_discovery(root, mode_target):
    base = root.parent / "modules"
    source = make_repo(base / "source")
    outer = make_repo(base / "outer")
    git(outer, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(source), "held/sub")
    tree = add_worktree(outer / "held" / "sub", root / "sub-tree")
    # The submodule's git data stays readable; only its working folder is locked.
    locked = {"parent": outer / "held", "main": outer / "held" / "sub"}[mode_target]
    locked.chmod(0)
    try:
        result = scan(root)
    finally:
        locked.chmod(0o700)

    assert len(result) == 1
    found = []
    for checkout in result[0].checkouts:
        found.append(checkout.path)
    assert tree in found
