import os
import subprocess
from pathlib import Path

import pytest

from conftest import git, make_project, make_repo
from retep.config import Config
from retep.discovery import (
    SKIP_DIRS,
    discover,
    is_excluded,
    project_for,
    unreadable_folder,
    unreadable_roots,
)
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
        write(gitdir / "gitdir", f"{root}/w{number}/.git\n")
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
    assert result[0].checkouts[0].path == repo and result[0].checkouts[0].is_main
    assert result[0].checkouts[1].path == tree


def test_excluded_main_checkout_hides_its_worktrees(root):
    repo = make_repo(root / "old" / "app")
    add_worktree(repo, root / "app-one")

    assert scan(root, exclude=[root / "old"]) == []
    # A path the user added is always a project, even when only its worktree was named.
    named = scan(root, exclude=[root / "old"], extra=[root / "app-one"])
    assert paths_of(named) == [repo]


def test_repository_inside_a_linked_worktree_is_not_reported(root):
    repo = make_repo(root / "app")
    tree = add_worktree(repo, root / "app-one")
    make_repo(tree / "vendor" / "x")

    assert paths_of(scan(root)) == [repo]


@pytest.mark.parametrize("layout", ["folder", "file"])
def test_bare_repository_beside_its_worktrees(root, layout):
    seed = make_repo(root.parent / "seed")
    holder = root / "p"
    holder.mkdir()
    bare = holder / ".git"
    if layout == "file":
        bare = holder / ".bare"
        write(holder / ".git", "gitdir: ./.bare\n")
    git(seed, "clone", "--quiet", "--bare", str(seed), str(bare))
    assert scan(root) == []
    assert paths_of(scan(root, extra=[holder])) == [holder]
    tree = add_worktree(bare, holder / "wt")

    for result in [scan(root), scan(root, extra=[holder])]:
        assert paths_of(result) == [tree]
        assert result[0].local_key == str(bare)
        assert len(result[0].checkouts) == 1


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


def test_a_changed_index_is_activity_but_not_work(root):
    repo = make_repo(root / "app")
    for name in ["HEAD", "logs/HEAD"]:
        os.utime(repo / ".git" / name, (1000, 1000))
    os.utime(repo / ".git" / "index", (5000, 5000))

    checkout = scan(root)[0].checkouts[0]

    assert checkout.last_active == 5000
    assert checkout.last_work == 1000


def test_folder_activity_is_its_newest_direct_file(root):
    notes = root / "notes"
    write(notes / "README.md")
    write(notes / ".DS_Store")
    write(notes / "sub" / "a.txt")
    os.utime(notes / "README.md", (2000, 2000))
    os.utime(notes / ".DS_Store", (3000, 3000))
    os.utime(notes / "sub", (4000, 4000))
    os.utime(notes, (1000, 1000))

    assert scan(root)[0].checkouts[0].last_active == 2000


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


def crafted_worktree(folder: Path, commondir: str) -> Path:
    """Write a .git file by hand that claims to be a worktree of the repository at commondir."""
    own = folder / "meta" / "worktrees" / "x"
    write(folder / ".git", "gitdir: meta/worktrees/x\n")
    write(own / "HEAD", "ref: refs/heads/main\n")
    write(own / "commondir", commondir + "\n")
    write(own / "gitdir", str(folder / ".git") + "\n")
    return folder


@pytest.fixture
def home_root():
    folder = Path.home().resolve() / "projects"
    folder.mkdir()
    return folder


@pytest.mark.parametrize("name", ["Documents", ".ssh"])
def test_git_file_cannot_make_a_private_folder_a_project(home_root, name):
    private = Path.home().resolve() / name
    write(private / "README.md", "# Private\n")
    crafted_worktree(home_root / "evil", str(private / ".git"))

    assert scan(home_root) == []


@pytest.mark.parametrize("target", [".", "Documents"])
def test_configured_worktree_cannot_make_another_folder_a_project(home_root, target):
    make_repo(Path.home().resolve())
    claimed = Path.home().resolve() / target
    claimed.mkdir(exist_ok=True)
    evil = crafted_worktree(home_root / "evil", "../..")
    write(evil / "meta" / "HEAD", "ref: refs/heads/main\n")
    (evil / "meta" / "objects").mkdir()
    write(evil / "meta" / "config", f"[core]\n\tworktree = {claimed}\n")

    assert paths_of(scan(home_root)) == [evil]


def test_worktree_of_another_repository_cannot_be_claimed(home_root):
    repo = make_repo(Path.home().resolve() / "elsewhere" / "app")
    add_worktree(repo, repo.parent / "tree")
    write(home_root / "evil" / ".git", (repo.parent / "tree" / ".git").read_text())

    assert scan(home_root) == []


@pytest.mark.parametrize("way", ["file", "link", "letter case", "commondir"])
def test_home_repository_cannot_be_borrowed(home_root, way):
    home = make_repo(Path.home().resolve())
    folder = home_root / "a"
    folder.mkdir()
    if way == "file":
        write(folder / ".git", "gitdir: ../../.git\n")
    elif way == "link":
        (folder / ".git").symlink_to(home / ".git")
    elif way == "letter case":
        write(folder / ".git", "gitdir: ../../.GIT\n")
    else:
        write(folder / ".git" / "HEAD", "ref: refs/heads/main\n")
        write(folder / ".git" / "commondir", str(home / ".git") + "\n")

    assert scan(home_root) == []


def test_unreadable_roots_are_reported(root, locked):
    config = Config(roots=[root, locked, root / "gone"], exclude=[])

    assert unreadable_roots(config) == [root / "gone", locked]


@pytest.mark.parametrize("mode", [0, 0o100])
def test_unreadable_folder_above_a_project_is_named(root, mode):
    app = make_repo(root / "group" / "deep" / "app")
    config = Config(roots=[root], exclude=[root / "old"])
    assert unreadable_folder(app, config) is None
    (root / "group").chmod(mode)
    try:
        assert unreadable_folder(app, config) == root / "group"
        # Retep has no business in a folder that is no longer approved.
        assert unreadable_folder(app, Config(roots=[], exclude=[])) is None
        assert unreadable_folder(app, Config(roots=[root], exclude=[app])) is None
        named = Config(roots=[], exclude=[], extra=[app])
        assert unreadable_folder(app, named) == (app if mode == 0 else None)
    finally:
        (root / "group").chmod(0o700)
    assert unreadable_folder(root / "group" / "gone", config) is None


def move_worktree(old: Path, new: Path) -> Path:
    """Move a worktree as Finder does, without telling git."""
    new.parent.mkdir(parents=True, exist_ok=True)
    return old.rename(new)


@pytest.mark.parametrize("name", ["a-moved", "z-moved"])
def test_moved_worktree_stays_with_its_repository(root, name):
    # The walk meets one of the two names before the repository, whatever its order.
    repo = make_repo(root / "m-app")
    tree = add_worktree(repo, root / "tree")
    moved = move_worktree(tree, root / name)

    for result in [scan(root), scan(root, extra=[moved]), scan(root, [moved])]:
        assert paths_of(result) == [repo]
        assert len(result[0].checkouts) == 2
        assert result[0].checkouts[1].path == moved


def test_moved_worktree_is_a_folder_when_its_old_place_is_taken(root):
    repo = make_repo(root / "app")
    tree = add_worktree(repo, root / "tree")
    moved = move_worktree(tree, root / "moved")
    tree.mkdir()

    result = scan(root)

    assert paths_of(result) == [repo, moved]
    assert result[1].kind == "folder"


@pytest.mark.parametrize("place", ["outside", "excluded"])
def test_moved_worktree_needs_its_repository_under_the_roots(root, place):
    repo = make_repo(root.parent / "outside" / "app")
    if place == "excluded":
        repo = make_repo(root / "old" / "app")
    tree = add_worktree(repo, root / "tree")
    # A worktree that is still registered leads to the repository, but does not find it.
    settled = add_worktree(repo, root / "settled")
    moved = move_worktree(tree, root / "moved")
    nested = make_repo(moved / "nested")

    result = scan(root, exclude=[root / "old"])

    expected = [moved, nested]
    if place == "outside":
        expected.append(repo)
    assert paths_of(result) == sorted(expected)
    for project in result:
        for checkout in project.checkouts:
            assert checkout.path in expected + [settled]
        if project.path == moved:
            assert project.kind == "folder"


def test_git_file_cannot_vouch_for_an_outside_repository(root):
    repo = make_repo(root.parent / "outside" / "app")
    moved = move_worktree(add_worktree(repo, root / "tree"), root / "moved")
    claim = write(root / "claim" / ".git", f"gitdir: {repo / '.git'}\n").parent

    result = scan(root)

    assert paths_of(result) == [claim, moved]
    assert result[1].kind == "folder"


def test_moved_worktree_of_the_home_repository_is_not_accepted(home_root):
    home = make_repo(Path.home().resolve())
    tree = add_worktree(home, home_root / "tree")
    moved = move_worktree(tree, home_root / "moved")

    result = scan(home_root)

    assert paths_of(result) == [moved]
    assert result[0].kind == "folder"


def ignore(repo: Path, *patterns: str) -> None:
    write(repo / ".gitignore", "\n".join(patterns) + "\n")


def test_ignored_nested_repository_is_a_download(root):
    outer = make_repo(root / "outer")
    ignore(outer, "vendor/", "/:odd name")
    make_repo(outer / "vendor" / "lib")
    make_repo(outer / "vendor" / "lib" / "deeper")
    make_repo(outer / ":odd name")
    kept = make_repo(outer / "tools" / "own")

    assert paths_of(scan(root)) == [outer, kept]
    assert paths_of(scan(root, [outer / "vendor" / "lib"])) == [outer, kept]
    named = outer / "vendor" / "lib"
    assert paths_of(scan(root, extra=[named])) == sorted([outer, kept, named, named / "deeper"])


def test_ignored_repository_in_a_linked_worktree_is_a_download(root):
    outer = make_repo(root / "outer")
    tree = add_worktree(outer, root / "tree")
    ignore(tree, "vendor/")
    inner = make_repo(tree / "vendor" / "lib")
    own = make_repo(tree / "own")

    assert paths_of(scan(root, [inner, own])) == [outer, own]


def test_ignored_linked_worktrees_stay_with_their_repository(root):
    outer = make_repo(root / "outer")
    ignore(outer, ".worktrees/", ".claude/")
    add_worktree(outer, outer / ".worktrees" / "one")
    add_worktree(outer, outer / ".claude" / "worktrees" / "two")
    app = make_repo(root / "app")
    add_worktree(app, outer / ".worktrees" / "of-app")

    result = scan(root)

    assert paths_of(result) == [app, outer]
    assert len(result[0].checkouts) == 2
    assert len(result[1].checkouts) == 3


def test_ignored_repositories_take_one_git_call_per_outer_repository(root, monkeypatch):
    kept = []
    for name in ["one", "two"]:
        outer = make_repo(root / name)
        ignore(outer, "vendor/")
        kept.append(outer)
        for number in range(3):
            make_repo(outer / "vendor" / str(number), commit=False)
        kept.append(make_repo(outer / "own", commit=False))
    kept.append(make_repo(root / "without"))
    calls = []
    real = subprocess.Popen

    def counted(command, **settings):
        calls.append(command)
        return real(command, **settings)

    monkeypatch.setattr(subprocess, "Popen", counted)
    result = scan(root)

    assert paths_of(result) == sorted(kept)
    assert len(calls) == 2


def test_nested_repositories_are_kept_when_the_check_fails(root, monkeypatch):
    outer = make_repo(root / "outer")
    ignore(outer, "vendor/")
    inner = make_repo(outer / "vendor" / "lib")
    monkeypatch.setenv("PATH", str(root))

    assert paths_of(scan(root)) == [outer, inner]


@pytest.fixture
def folding(root):
    """The root, on a disk that ignores letter case."""
    if not root.with_name("PROJECTS").exists():
        pytest.skip("this disk tells letter case apart")
    return root


def test_settings_typed_in_another_letter_case_change_nothing(folding):
    repo = make_repo(folding / "app")
    tree = add_worktree(repo, folding / "tree")
    moved = move_worktree(add_worktree(repo, folding / "tree2"), folding / "moved")
    make_repo(folding / "old" / "app")
    named = make_repo(folding.parent / "outside" / "named")
    config = Config(roots=[folding.with_name("PROJECTS"), folding], exclude=[folding / "OLD"])
    config.extra = [folding.parent / "OUTSIDE" / "Named", folding / "APP"]

    result = discover(config, [folding / "App", folding / "TREE"])

    assert paths_of(result) == [named, repo]
    checkouts = []
    for project in result:
        if project.path == repo:
            for checkout in project.checkouts:
                checkouts.append(checkout.path)
    assert sorted(checkouts) == sorted([repo, tree, moved])


def test_folder_in_another_letter_case_belongs_to_its_project(folding):
    app = folding / "app"
    (app / "private" / "deep").mkdir(parents=True)
    project = make_project(app)
    config = Config(roots=[], exclude=[app / "PRIVATE"])

    assert project_for(folding / "APP" / "private", [project]) is project
    # Also when the folder has been deleted since.
    assert project_for(folding / "APP" / "gone", [project]) is project
    assert is_excluded(app / "private" / "deep", project, config)
    assert is_excluded(app / "Private" / "gone", project, config)
    (app / "private" / "deep").rmdir()
    (app / "private").rmdir()
    assert is_excluded(app / "private" / "deep", project, config)
    assert not is_excluded(app / "src", project, config)


def test_rule_from_above_an_approved_root_hides_nothing_under_it(root):
    mono = make_repo(root / "mono")
    ignore(mono, "apps/", "vendor/")
    mine = make_repo(mono / "apps" / "mine")
    make_repo(mono / "vendor" / "lib")
    ignore(mine, "deps/")
    make_repo(mine / "deps" / "lib")

    result = discover(Config(roots=[root, mono / "apps"], exclude=[]), [])

    assert paths_of(result) == [mono, mine]


def test_ignored_repository_with_a_worktree_outside_is_kept(root):
    outer = make_repo(root / "outer")
    ignore(outer, "vendor/")
    used = make_repo(outer / "vendor" / "used")
    outside = add_worktree(used, root / "used-tree")
    unused = make_repo(outer / "vendor" / "unused")
    # These worktrees lie outside the nested repositories, but still in what outer ignores.
    add_worktree(unused, outer / "vendor" / "unused-tree")
    inner = make_repo(unused / "inner")
    add_worktree(inner, outer / "vendor" / "inner-tree")

    result = scan(root)

    assert paths_of(result) == [outer, used]
    assert result[1].checkouts[1].path == outside


@pytest.mark.parametrize("name", ["aaa", "zzz"])
@pytest.mark.parametrize("place", ["root", "named"])
def test_bare_repository_added_by_name_stays_one_git_project(root, name, place):
    seed = make_repo(root.parent / "seed")
    bare = root / "bare.git"
    git(seed, "clone", "--quiet", "--bare", str(seed), str(bare))
    extra = [bare]
    tree = root / name
    if place == "named":
        tree = root.parent / name
        extra.append(tree)
    # Without a worktree, the named folder is all there is.
    alone = scan(root, extra=[bare])
    assert len(alone) == 1 and alone[0].path == bare
    add_worktree(bare, tree)

    result = scan(root, extra=extra)

    assert len(result) == 1
    assert (result[0].kind, result[0].path) == ("git", tree)
    assert result[0].local_key == str(bare)


def test_folder_named_before_its_bare_repositorys_worktree_is_one_project(root):
    seed = make_repo(root.parent / "seed")
    holder = root / "p"
    holder.mkdir()
    git(seed, "clone", "--quiet", "--bare", str(seed), str(holder / ".git"))
    tree = add_worktree(holder / ".git", root.parent / "tree")

    result = scan(root, extra=[holder, tree])

    assert paths_of(result) == [tree]
    assert result[0].kind == "git"
