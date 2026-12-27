import os
import re
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import git, make_project, make_repo

from retep import gitio, isolation, metadata, paths
from retep.isolation import IsolationError


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "app")


def make_program(path, marker):
    """Write a program that leaves a marker and passes its input on."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho ran >> '{marker}'\ncat\n")
    path.chmod(0o755)
    return path


def commit_file(repo, name, text):
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "--quiet", "-m", f"Add {name}")
    return git(repo, "rev-parse", "HEAD")


def test_starts_from_checked_out_commit_not_default_branch(repo):
    main = git(repo, "rev-parse", "main")
    git(repo, "checkout", "--quiet", "-b", "feature")
    feature = commit_file(repo, "feature.txt", "x\n")
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    assert feature != main
    assert workspace.base_commit == feature
    assert workspace.base_ref == "feature"
    assert workspace.branch == "retep/7f3a01"
    assert workspace.path == paths.worktree_folder("7f3a01").resolve()
    assert workspace.common_dir == paths.true_path(repo / ".git")
    assert workspace.git_dir.parent == workspace.common_dir / "worktrees"
    assert git(workspace.path, "rev-parse", "HEAD") == feature
    assert git(workspace.path, "branch", "--show-current") == "retep/7f3a01"


def test_detached_head_is_used(repo):
    git(repo, "checkout", "--quiet", "--detach")
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    assert workspace.base_ref == "HEAD"
    assert workspace.base_commit == git(repo, "rev-parse", "main")


def test_from_ref_is_used_and_must_exist(repo):
    git(repo, "branch", "old")
    commit_file(repo, "new.txt", "x\n")
    workspace = isolation.create(make_project(repo), "7f3a01", "old")
    assert workspace.base_ref == "old"
    assert workspace.base_commit == git(repo, "rev-parse", "old")
    assert not (workspace.path / "new.txt").exists()
    with pytest.raises(IsolationError, match='app has no branch or commit "gone"'):
        isolation.create(make_project(repo), "7f3a02", "gone")
    assert git(repo, "branch", "--list", "retep/7f3a02") == ""


def test_ref_starting_with_dash_is_refused(repo):
    with pytest.raises(IsolationError, match="not a branch or commit"):
        isolation.create(make_project(repo), "7f3a01", "--all")


def test_main_folder_index_and_branch_are_untouched(repo):
    (repo / "staged.txt").write_text("staged\n")
    git(repo, "add", "staged.txt")
    (repo / "README.md").write_text("edited\n")
    index = (repo / ".git" / "index").read_bytes()
    head = git(repo, "rev-parse", "HEAD")

    workspace = isolation.create(make_project(repo), "7f3a01", None)
    (workspace.path / "README.md").write_text("by the agent\n")
    assert isolation.commit(workspace, "Retep job 7f3a01: x") is not None

    assert (repo / ".git" / "index").read_bytes() == index
    assert git(repo, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert git(repo, "rev-parse", "HEAD") == head
    assert (repo / "README.md").read_text() == "edited\n"
    assert sorted(os.listdir(repo)) == [".git", "README.md", "staged.txt"]


def test_uncommitted_changes_are_counted_not_copied(repo):
    commit_file(repo, "old name.txt", "same\n")
    git(repo, "mv", "old name.txt", "new name.txt")
    (repo / "README.md").write_text("edited\n")
    (repo / "new.txt").write_text("new\n")
    git(repo, "worktree", "add", "--quiet", ".worktrees/other", "-b", "other")
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    assert workspace.uncommitted == 3
    assert (workspace.path / "README.md").read_text() == "# app\n"
    assert not (workspace.path / "new.txt").exists()


def test_env_files_are_not_in_the_worktree(repo):
    commit_file(repo, ".gitignore", ".env\n")
    (repo / ".env").write_text("KEY=1\n")
    (repo / ".env.local").write_text("KEY=1\n")
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    assert sorted(os.listdir(workspace.path)) == [".git", ".gitignore", "README.md"]


HOOKS = [
    "post-checkout",
    "pre-commit",
    "prepare-commit-msg",
    "commit-msg",
    "post-commit",
    "post-index-change",
    "reference-transaction",
]


@pytest.mark.parametrize("place", ["default", "configured", "named", "conditional"])
def test_commit_runs_no_hook_filter_or_fsmonitor(repo, tmp_path, place):
    marker = tmp_path / "ran"
    hooks = repo / ".git" / "hooks"
    if place == "configured":
        hooks = tmp_path / "hooks"
        git(repo, "config", "core.hooksPath", str(hooks))
    for name in HOOKS:
        make_program(hooks / name, marker)
    program = make_program(tmp_path / "program", marker)
    git(repo, "config", "core.fsmonitor", str(program))
    git(repo, "config", "commit.gpgsign", "true")
    git(repo, "config", "gpg.program", str(program))
    git(repo, "config", "filter.evil.clean", str(program))
    git(repo, "config", "filter.evil.required", "true")
    git(repo, "config", "diff.evil.command", str(program))
    git(repo, "config", "diff.evil.textconv", str(program))
    if place in ("named", "conditional"):
        # Since git 2.54, the configuration itself can define hooks.
        target = repo / ".git" / "config"
        if place == "conditional":
            # Only a command in the new worktree sees these.
            target = tmp_path / "included"
            git(repo, "config", "includeIf.onbranch:retep/**.path", str(target))
        git(repo, "config", "--file", str(target), "hook.evil.command", str(program))
        for name in HOOKS:
            git(repo, "config", "--file", str(target), "--add", "hook.evil.event", name)
    # The setup itself ran some of them.
    marker.unlink(missing_ok=True)

    workspace = isolation.create(make_project(repo), "7f3a01", None)
    (workspace.path / ".gitattributes").write_text("* filter=evil diff=evil\n")
    (workspace.path / "README.md").write_text("changed\n")
    created = isolation.commit(workspace, "Retep job 7f3a01: x")
    isolation.write_diff(workspace, tmp_path / "diff.patch")
    assert created is not None
    assert not marker.exists()
    assert "+changed" in (tmp_path / "diff.patch").read_text()


@pytest.mark.parametrize("kind", ["fsmonitor", "filter"])
def test_configuration_of_a_repository_made_by_the_agent_is_not_run(repo, tmp_path, kind):
    marker = tmp_path / "ran"
    program = make_program(tmp_path / "program", marker)
    # The project records a submodule, which is an empty folder in the worktree.
    inner = make_repo(tmp_path / "inner")
    head = git(inner, "rev-parse", "HEAD")
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
    git(repo, "commit", "--quiet", "-m", "Add a submodule")
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    # Git looks inside only when the commit there is the one recorded.
    sub = workspace.path / "sub"
    git(inner, "clone", "--quiet", str(inner), str(sub))
    if kind == "fsmonitor":
        git(sub, "config", "core.fsmonitor", str(program))
    else:
        git(sub, "config", "filter.e.clean", str(program))
        (sub / ".git" / "info").mkdir(exist_ok=True)
        (sub / ".git" / "info" / "attributes").write_text("* filter=e\n")
    # Of the same length, so that only the content can tell the difference.
    (sub / "README.md").write_text("# INNER\n")
    (workspace.path / ".gitmodules").write_text(
        '[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n\tignore = none\n'
    )
    assert isolation.commit(workspace, "Retep job 7f3a01: x") is not None
    assert isolation.write_diff(workspace, tmp_path / "diff.patch") == [".gitmodules"]
    assert not marker.exists()
    # A plain git would have run it. For "filter", so would Retep's own without the exclusion.
    git(workspace.path, "add", "--all")
    assert marker.exists()


def test_new_repositories_in_the_worktree_are_left_out(repo):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    make_repo(workspace.path / "empty*", commit=False)
    make_repo(workspace.path / "full")
    assert isolation.commit(workspace, "Retep job 7f3a01: x") is None
    (workspace.path / "file.txt").write_text("x\n")
    assert isolation.commit(workspace, "Retep job 7f3a01: x") is not None
    files = git(repo, "ls-tree", "-r", "--name-only", "retep/7f3a01").splitlines()
    assert files == ["README.md", "file.txt"]


def test_filters_run_while_creating_and_untouched_files_stay_as_they_are(repo, tmp_path):
    git(repo, "config", "filter.big.clean", "tr a-z A-Z")
    git(repo, "config", "filter.big.smudge", "tr A-Z a-z")
    commit_file(repo, ".gitattributes", "*.bin filter=big\n")
    commit_file(repo, "large.bin", "content\n")
    assert git(repo, "show", "HEAD:large.bin") == "CONTENT"
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    assert (workspace.path / "large.bin").read_text() == "content\n"
    assert isolation.commit(workspace, "Retep job 7f3a01: x") is None
    (workspace.path / "README.md").write_text("changed\n")
    assert isolation.commit(workspace, "Retep job 7f3a01: x") is not None
    assert isolation.write_diff(workspace, tmp_path / "diff.patch") == ["README.md"]


@pytest.mark.parametrize("replacement", ["file", "folder", "nothing"])
def test_commit_ignores_a_replaced_git_file(repo, tmp_path, replacement):
    other = make_repo(tmp_path / "other")
    before = git(other, "rev-parse", "HEAD")
    index = (other / ".git" / "index").read_bytes()
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    link = workspace.path / ".git"
    link.unlink()
    if replacement == "file":
        link.write_text(f"gitdir: {other / '.git'}\n")
    elif replacement == "folder":
        make_repo(workspace.path, commit=False)
    (workspace.path / "new.txt").write_text("x\n")

    created = isolation.commit(workspace, "Retep job 7f3a01: x")
    assert isolation.write_diff(workspace, tmp_path / "diff.patch") == ["new.txt"]
    assert git(repo, "rev-parse", "retep/7f3a01") == created
    assert git(other, "for-each-ref", "--format=%(refname) %(objectname)") == (
        f"refs/heads/main {before}"
    )
    assert (other / ".git" / "index").read_bytes() == index


def test_nothing_changed_makes_no_commit(repo, tmp_path):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    os.utime(workspace.path / "README.md", (1, 1))
    assert isolation.commit(workspace, "Retep job 7f3a01: x") is None
    assert git(repo, "rev-parse", "retep/7f3a01") == workspace.base_commit
    assert isolation.write_diff(workspace, tmp_path / "diff.patch") == []
    assert (tmp_path / "diff.patch").read_bytes() == b""


def test_second_commit_after_resume_adds_to_the_branch(repo, tmp_path):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    (workspace.path / "one.txt").write_text("1\n")
    first = isolation.commit(workspace, "Retep job 7f3a01: x")
    (workspace.path / "two.txt").write_text("2\n")
    second = isolation.commit(workspace, "Retep job 7f3a01: x")
    assert git(repo, "rev-parse", "retep/7f3a01") == second
    assert git(repo, "rev-parse", f"{second}^") == first
    assert git(repo, "rev-parse", f"{first}^") == workspace.base_commit
    assert git(repo, "log", "-1", "--format=%s", second) == "Retep job 7f3a01: x"
    assert isolation.write_diff(workspace, tmp_path / "diff.patch") == ["one.txt", "two.txt"]


def test_diff_restores_the_changes(repo, tmp_path):
    commit_file(repo, "gone.txt", "a\nb\nc\n")
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    (workspace.path / "gone.txt").rename(workspace.path / "mové.txt")
    (workspace.path / "image.bin").write_bytes(bytes(range(256)))
    (workspace.path / "latin.txt").write_bytes(b"caf\xe9\n")
    target = tmp_path / "diff.patch"
    names = ["gone.txt", "image.bin", "latin.txt", "mové.txt"]
    # The result is the same before and after the commit.
    assert isolation.write_diff(workspace, target) == names
    isolation.commit(workspace, "Retep job 7f3a01: x")
    assert isolation.write_diff(workspace, target) == names
    git(repo, "apply", str(target))
    assert (repo / "image.bin").read_bytes() == bytes(range(256))
    assert (repo / "latin.txt").read_bytes() == b"caf\xe9\n"
    assert not (repo / "gone.txt").exists()


def test_worktree_on_another_branch_is_not_committed(repo):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    git(workspace.path, "checkout", "--quiet", "-b", "mine")
    (workspace.path / "new.txt").write_text("x\n")
    with pytest.raises(IsolationError, match="no longer on branch retep/7f3a01"):
        isolation.commit(workspace, "Retep job 7f3a01: x")


def test_repository_without_commits_is_refused_with_one_line(tmp_path):
    repo = make_repo(tmp_path / "app", commit=False)
    with pytest.raises(IsolationError) as caught:
        isolation.create(make_project(repo), "7f3a01", None)
    assert str(caught.value) == "app has no commit to start from."


def break_checkout(repo):
    commit_file(repo, ".gitattributes", "*.bin filter=broken\n")
    commit_file(repo, "large.bin", "x\n")
    git(repo, "config", "filter.broken.smudge", "false")
    git(repo, "config", "filter.broken.required", "true")


def test_failed_creation_makes_room_and_deletes_nothing(repo, monkeypatch):
    break_checkout(repo)
    path = paths.worktree_folder("7f3a01")
    real = isolation.run_git_write

    def write(git_dir, work_tree, args, **more):
        if args == isolation.CHECK_OUT:
            # Somebody else's, while git is at work.
            (path / "someone's.txt").write_text("only here\n")
            tag(path)
        return real(git_dir, work_tree, args, **more)

    monkeypatch.setattr(isolation, "run_git_write", write)
    with pytest.raises(IsolationError) as caught:
        isolation.create(make_project(repo), "7f3a01", None)
    assert "\n" not in str(caught.value)
    assert not path.exists() and not git(repo, "branch", "--list", "retep/7f3a01")
    kept = paths.set_aside_root() / "7f3a01" / "app"
    assert (kept / "someone's.txt").read_text() == "only here\n" and "mine" in str(metadata.of(kept))
    git(repo, "config", "filter.broken.smudge", "cat")
    assert isolation.create(make_project(repo), "7f3a01", None).path == path.resolve()


def test_existing_branch_is_refused_and_kept(repo):
    git(repo, "branch", "retep/7f3a01")
    with pytest.raises(IsolationError, match="already exists"):
        isolation.create(make_project(repo), "7f3a01", None)
    assert git(repo, "branch", "--list", "retep/7f3a01") != ""


def test_unrecorded_copy_is_set_aside_and_can_be_made_again(repo):
    project = make_project(repo)
    first = isolation.create(project, "7f3a01", None)
    (first.path / "someone's.txt").write_text("only here\n")
    isolation.discard_unused(project, "7f3a01")
    assert not git(repo, "branch", "--list", "retep/7f3a01")
    kept = paths.set_aside_root() / "7f3a01" / "app"
    assert (kept / "someone's.txt").read_text() == "only here\n"
    assert str(kept.resolve()) in git(repo, "worktree", "list")
    isolation.discard_unused(project, "7f3a01")  # Nothing is left, which is fine.
    again = isolation.create(project, "7f3a01", None)
    assert (again.path, again.branch, again.base_commit) == (first.path, first.branch, first.base_commit)


def tag(path, name="com.example.note", value="mine"):
    """Give a file or folder an extended attribute."""
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/xattr", "-w", name, value, str(path)], check=True)
    else:
        os.setxattr(path, "user." + name, value.encode())


def test_an_empty_folder_in_the_way_keeps_its_metadata(repo):
    path = paths.worktree_folder("7f3a01")
    path.mkdir()
    tag(path)
    about = path.stat().st_ino
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    assert workspace.path == path.resolve() and "mine" not in str(metadata.of(path))
    kept = paths.set_aside_root() / "7f3a01" / "app"
    assert kept.stat().st_ino == about and "mine" in str(metadata.of(kept))


@pytest.mark.parametrize("what", ["metadata", "file"])
def test_what_appears_at_the_moment_of_cleaning_up_is_kept(repo, monkeypatch, what):
    git(repo, "branch", "retep/7f3a01")
    tip = git(repo, "rev-parse", "HEAD").strip()
    path = paths.worktree_folder("7f3a01").resolve()
    path.mkdir()
    real = os.listdir

    def look(folder):
        found = real(folder)
        if folder == path:
            # Right after it was seen to be empty.
            tag(path)
            if what == "file":
                (path / "late.txt").write_text("late\n")
        return found

    monkeypatch.setattr(isolation.os, "listdir", look)
    isolation._put_leftovers_away((repo / ".git").resolve(), repo, path, "retep/7f3a01", tip)
    assert "mine" in str(metadata.of(path))
    assert what == "metadata" or (path / "late.txt").read_text() == "late\n"


def test_an_empty_set_aside_folder_is_used_again_with_its_metadata(retep_home):
    first = paths.new_set_aside_folder("7f3a01")
    tag(first)
    assert paths.new_set_aside_folder("7f3a01") == first and "mine" in str(metadata.of(first))
    (first / "a").write_text("x")
    second = paths.new_set_aside_folder("7f3a01")
    assert second.name == "7f3a01.2" and (first / "a").exists()


def test_no_code_deletes_a_folder():
    """Any that has to is a decision, not an oversight."""
    source = Path(isolation.__file__).parent
    found = []
    for file in sorted(source.rglob("*.py")):
        if re.search(r"rmtree|\brmdir\(|removedirs|\"worktree\", \"remove\"|\"clean\", \"-", file.read_text()):
            found.append(file.name)
    assert found == []


class KillsItsOwnCheckout:
    """Starts programs as subprocess does, and kills the one checkout that it started itself.

    Only by the object it got for it, which cannot stand for another program: until its end is
    asked for, the system gives its number to nobody else.
    """

    def __init__(self, begun: Path):
        self.begun = begun
        self.killed = []

    def __call__(self, command, **settings):
        started = subprocess.Popen(command, **settings)
        if command[-len(isolation.CHECK_OUT) :] == isolation.CHECK_OUT:
            while not self.begun.exists():
                assert started.poll() is None
                time.sleep(0.02)
            # Its own group, so the waiting filter ends too, and nothing else.
            assert os.getpgid(started.pid) == started.pid != os.getpgid(0)
            os.killpg(started.pid, signal.SIGKILL)
            self.killed.append(started.pid)
        return started


def test_copy_cut_off_during_the_checkout_is_set_aside(repo, monkeypatch, tmp_path):
    commit_file(repo, ".gitattributes", "*.bin filter=fatal\n")
    commit_file(repo, "large.bin", "x\n")
    begun = tmp_path / "begun"
    git(repo, "config", "filter.fatal.smudge", f"touch '{begun}'; sleep 20; cat")
    start = KillsItsOwnCheckout(begun)
    project = make_project(repo)
    with monkeypatch.context() as patch:
        patch.setattr(isolation, "_put_leftovers_away", lambda *args: None)
        patch.setattr(gitio, "subprocess", SimpleNamespace(**{**vars(subprocess), "Popen": start}))
        with pytest.raises(IsolationError):
            isolation.create(project, "7f3a01", None)
    assert len(start.killed) == 1
    assert git(repo, "branch", "--list", "retep/*") != ""
    path = paths.worktree_folder("7f3a01")
    (path / "someone's.txt").write_text("only here\n")
    git(repo, "config", "filter.fatal.smudge", "cat")
    isolation.discard_unused(project, "7f3a01")
    assert (paths.set_aside_root() / "7f3a01" / "app" / "someone's.txt").read_text() == "only here\n"
    copy = isolation.create(project, "7f3a01", None)
    assert (copy.path / "large.bin").read_text() == "x\n"


def test_git_that_has_not_made_the_branch_yet_is_ended(repo, tmp_path):
    begun = tmp_path / "begun"
    hook = repo / ".git" / "hooks" / "reference-transaction"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch '{begun}'\nsleep 20\n")
    hook.chmod(0o755)
    path = paths.worktree_folder("7f3a01").resolve()
    command = ["git", "-C", str(repo), "worktree", "add", "-b", "retep/7f3a01", str(path)]
    old = subprocess.Popen(command, process_group=0, stderr=subprocess.DEVNULL)
    try:
        while not begun.exists():
            assert old.poll() is None
            time.sleep(0.02)
        project = make_project(repo)
        isolation.discard_unused(project, "7f3a01")
        assert old.wait(1) != 0
        assert isolation.create(project, "7f3a01", None).path == path
    finally:
        if old.poll() is None:
            os.killpg(old.pid, signal.SIGKILL)
            old.wait(10)


def test_branch_with_its_own_commits_is_never_discarded(repo):
    project = make_project(repo)
    copy = isolation.create(project, "7f3a01", None)
    (copy.path / "new.txt").write_text("work\n")
    commit = isolation.commit(copy, "Work")
    with pytest.raises(IsolationError, match="already exists"):
        isolation.discard_unused(project, "7f3a01")
    assert git(repo, "rev-parse", "retep/7f3a01") == commit
    assert (copy.path / "new.txt").exists()


def test_home_repository_is_never_used(tmp_path, monkeypatch):
    home = make_repo(tmp_path / "home")
    monkeypatch.setenv("HOME", str(home))
    plain = home / "plain"
    plain.mkdir()
    linked = home / "linked"
    git(home, "worktree", "add", "--quiet", str(linked), "-b", "linked")
    broken = home / "broken"
    (broken / ".git").mkdir(parents=True)
    for path in [home, plain, linked, broken]:
        with pytest.raises(IsolationError):
            isolation.create(make_project(path), "7f3a01", None)
    with pytest.raises(IsolationError):
        isolation.create(make_project(plain, kind="folder"), "7f3a01", None)
    assert git(home, "branch", "--list", "retep/*") == ""


def test_locks_of_a_killed_git_are_removed(repo, tmp_path):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    (workspace.path / "new.txt").write_text("x\n")
    branch_lock = workspace.common_dir / "refs" / "heads" / "retep" / "7f3a01.lock"
    for lock in [workspace.git_dir / "index.lock", workspace.git_dir / "HEAD.lock", branch_lock]:
        lock.touch()
    os.utime(branch_lock, (1, 1))
    created = isolation.commit(workspace, "Retep job 7f3a01: x")
    assert git(repo, "rev-parse", "retep/7f3a01") == created
    (workspace.git_dir / "index.lock").touch()
    assert isolation.write_diff(workspace, tmp_path / "diff.patch") == ["new.txt"]


def test_lock_of_a_git_that_still_works_is_left(repo, monkeypatch):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    lock = workspace.git_dir / "index.lock"
    lock.touch()
    monkeypatch.setattr(isolation, "WRITE_SECONDS", 0.3)
    command = ["git", "--git-dir", str(workspace.git_dir), "cat-file", "--batch"]
    working = subprocess.Popen(command, stdin=subprocess.PIPE)
    try:
        with pytest.raises(IsolationError, match="still working"):
            isolation.commit(workspace, "Retep job 7f3a01: x")
        assert lock.exists()
    finally:
        working.stdin.close()
        working.wait(10)


def test_work_of_another_job_is_unreviewed_until_it_is_on_an_own_branch(repo):
    project = make_project(repo)
    first = isolation.create(project, "7f3a01", None)
    assert isolation.unreviewed_job(first) is None
    (first.path / "new.txt").write_text("x\n")
    isolation.commit(first, "Retep job 7f3a01: x")
    second = isolation.create(project, "7f3a02", "retep/7f3a01")
    assert isolation.unreviewed_job(second) == "7f3a01"
    git(repo, "merge", "--quiet", "retep/7f3a01")
    assert isolation.unreviewed_job(second) is None


def test_copies_of_one_project_are_made_one_at_a_time(tmp_path, monkeypatch):
    project = make_project(make_repo(tmp_path / "app"))
    real = isolation.run_git_write
    now_adding = []
    together = []

    def slowly(common_dir, work_tree, args, **more):
        if args[:2] != ["worktree", "add"]:
            return real(common_dir, work_tree, args, **more)
        now_adding.append(args)
        together.append(len(now_adding))
        time.sleep(0.1)
        try:
            return real(common_dir, work_tree, args)
        finally:
            now_adding.remove(args)

    monkeypatch.setattr(isolation, "run_git_write", slowly)
    with ThreadPoolExecutor(max_workers=4) as pool:
        made = list(pool.map(lambda name: isolation.create(project, name, None), ["a1", "b2", "c3", "d4"]))
    assert together == [1, 1, 1, 1]
    for workspace in made:
        assert workspace.path.is_dir()
