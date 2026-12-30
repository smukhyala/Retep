import os
import re
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import git, make_project, make_repo, open_git, someone_elses_branch

from retep import gitio, isolation, metadata, paths, renames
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
    assert workspace.path == paths.worktree_folder("7f3a01")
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
        if args[0] == "checkout":
            # Somebody else's, while git is at work.
            (work_tree / "someone's.txt").write_text("only here\n")
            tag(work_tree)
        return real(git_dir, work_tree, args, **more)

    monkeypatch.setattr(isolation, "run_git_write", write)
    with pytest.raises(IsolationError) as caught:
        isolation.create(make_project(repo), "7f3a01", None)
    assert "\n" not in str(caught.value)
    assert not path.exists() and not git(repo, "branch", "--list", "retep/7f3a01")
    kept = paths.set_aside_root() / "7f3a01" / "app"
    assert (kept / "someone's.txt").read_text() == "only here\n" and "mine" in str(metadata.of(kept))
    git(repo, "config", "filter.broken.smudge", "cat")
    assert isolation.create(make_project(repo), "7f3a01", None).path == path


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


def test_an_empty_set_aside_folder_is_used_again_with_its_metadata(retep_home):
    first = paths.new_set_aside_folder("7f3a01")
    tag(first)
    assert paths.new_set_aside_folder("7f3a01") == first and "mine" in str(metadata.of(first))
    (first / "a").write_text("x")
    second = paths.new_set_aside_folder("7f3a01")
    assert second.name == "7f3a01.2" and (first / "a").exists()


# Something that comes at the worst moment


def empty_with_tag(path):
    path.mkdir()
    tag(path)
    return path.stat().st_ino


@pytest.mark.parametrize("what", ["empty folder", "folder", "file", "link", "other worktree"])
@pytest.mark.parametrize("moment", ["before", "after the link check", "while git works", "at the move"])
def test_what_somebody_puts_where_a_copy_goes_stays_there(repo, monkeypatch, tmp_path, what, moment):
    """It is neither replaced, followed nor moved, and once it is gone a retry works."""
    place_of_copy = paths.home().resolve() / "worktrees" / "7f3a01"
    real_folder, real_write, real_move = paths.worktree_folder, isolation.run_git_write, renames.move_new
    target = tmp_path / "target"
    target.mkdir()
    placed = []

    def place():
        if placed:
            return
        if what == "empty folder":
            empty_with_tag(place_of_copy)
        elif what == "folder":
            place_of_copy.mkdir()
            (place_of_copy / "mine.txt").write_text("only here\n")
        elif what == "file":
            place_of_copy.write_text("only here\n")
        elif what == "link":
            place_of_copy.symlink_to(target)
        else:
            git(repo, "worktree", "add", "-q", "-b", "somebody", str(place_of_copy))
        placed.append(place_of_copy.lstat().st_ino)

    def folder(job_id):
        found = real_folder(job_id)
        if moment == "after the link check":
            place()
        return found

    def write(git_dir, work_tree, args, **more):
        if args[0] == "checkout" and moment == "while git works":
            place()
        assert str(place_of_copy) not in args
        return real_write(git_dir, work_tree, args, **more)

    def move(source, to):
        if to == place_of_copy and moment == "at the move":
            place()
        return real_move(source, to)

    paths.worktree_folder("7f3a01")
    if moment == "before":
        place()
    monkeypatch.setattr(paths, "worktree_folder", folder)
    monkeypatch.setattr(isolation, "run_git_write", write)
    monkeypatch.setattr(renames, "move_new", move)
    project = make_project(repo)
    for _ in range(2):
        with pytest.raises((IsolationError, RuntimeError)) as caught:
            isolation.create(project, "7f3a01", None)
        assert str(place_of_copy) in str(caught.value) or "7f3a01 is a link" in str(caught.value)
        assert place_of_copy.lstat().st_ino == placed[0], "it is still in its place"
        assert not git(repo, "branch", "--list", "retep/7f3a01")
        assert list(target.iterdir()) == []
    if what != "link":
        isolation.discard_unused(project, "7f3a01")  # As after a crash.
    assert place_of_copy.lstat().st_ino == placed[0]
    if what == "empty folder":
        assert "mine" in str(metadata.of(place_of_copy))
    elif what == "folder":
        assert (place_of_copy / "mine.txt").read_text() == "only here\n"
    elif what == "file":
        assert place_of_copy.read_text() == "only here\n"
    elif what == "link":
        assert place_of_copy.readlink() == target
    else:
        assert git(place_of_copy, "rev-parse", "--abbrev-ref", "HEAD").strip() == "somebody"
    place_of_copy.rename(tmp_path / "taken away")
    workspace = isolation.create(project, "7f3a01", None)
    assert workspace.path == place_of_copy and git(place_of_copy, "status", "--porcelain") == ""
    assert f"worktree {place_of_copy}\n" in git(repo, "worktree", "list", "--porcelain")


@pytest.mark.parametrize("what", ["link", "folder", "file"])
@pytest.mark.parametrize("moment", ["after the path is known", "after it was looked at"])
@pytest.mark.parametrize("way", ["discard_unused", "set_aside"])
def test_cleaning_up_follows_no_link_and_moves_nothing_of_others(repo, monkeypatch, tmp_path, what, moment, way):
    """Something takes the place of a copy just before it is cleaned up."""
    project = make_project(repo)
    workspace = isolation.create(project, "7f3a01", None)
    (workspace.path / "work.txt").write_text("the job's\n")
    # Even one that looks like a copy.
    target = tmp_path / "target"
    target.mkdir()
    (target / ".git").write_text((workspace.path / ".git").read_text())
    (target / "mine.txt").write_text("only here\n")
    before = sorted(target.iterdir())
    elsewhere = tmp_path / "elsewhere"
    real_folder, real_move = paths.worktree_folder, renames.move_new
    placed = []

    def exchange():
        if placed:
            return
        workspace.path.rename(elsewhere)
        if what == "link":
            workspace.path.symlink_to(target)
        elif what == "folder":
            workspace.path.mkdir()
            (workspace.path / "mine.txt").write_text("only here\n")
        else:
            workspace.path.write_text("only here\n")
        placed.append(workspace.path.lstat().st_ino)

    def folder(job_id):
        found = real_folder(job_id)
        if moment == "after the path is known":
            exchange()
        return found

    def move(source, to):
        if moment == "after it was looked at":
            exchange()
        return real_move(source, to)

    monkeypatch.setattr(paths, "worktree_folder", folder)
    monkeypatch.setattr(renames, "move_new", move)
    if way == "set_aside":
        paths.worktree_folder("7f3a01")
        with pytest.raises(IsolationError):
            isolation.set_aside(workspace, repo)
    elif moment == "after it was looked at":
        with pytest.raises(IsolationError, match="left alone"):
            isolation.discard_unused(project, "7f3a01")
    else:
        isolation.discard_unused(project, "7f3a01")
    assert workspace.path.lstat().st_ino == placed[0], "it is still in its place"
    if what == "link":
        assert workspace.path.readlink() == target
    assert sorted(target.iterdir()) == before and (target / "mine.txt").read_text() == "only here\n"
    assert (elsewhere / "work.txt").read_text() == "the job's\n"


@pytest.mark.parametrize("way", ["discard_unused", "set_aside"])
@pytest.mark.parametrize("first", ["somebody's", "the job's"])
def test_what_was_checked_is_what_is_moved(repo, monkeypatch, tmp_path, way, first):
    """One folder is there when it is opened, the other during the check, and the first at the move."""
    project = make_project(repo)
    workspace = isolation.create(project, "7f3a01", None)
    (workspace.path / "work.txt").write_text("the job's\n")
    foreign, away = tmp_path / "foreign", tmp_path / "away"
    foreign.mkdir()
    (foreign / "mine.txt").write_text("only here\n")
    tag(foreign)
    if first == "somebody's":
        workspace.path.rename(away)
        foreign.rename(workspace.path)
        foreign, away = away, foreign
    # Now `foreign` is the one that takes the place for a while, and `away` is free.
    about = workspace.path.stat().st_ino
    real_text, real_move = isolation._plain_text, renames.move_new
    steps = []

    def text(file, *folder):
        if steps or Path(file).name != ".git":
            return real_text(file, *folder)
        steps.append("check")
        workspace.path.rename(away)
        foreign.rename(workspace.path)
        found = real_text(file, *folder)
        workspace.path.rename(foreign)
        away.rename(workspace.path)
        return found

    def move(source, target):
        steps.append("move")
        return real_move(source, target)

    monkeypatch.setattr(isolation, "_plain_text", text)
    monkeypatch.setattr(renames, "move_new", move)

    def clean_up():
        if way == "set_aside":
            return isolation.set_aside(workspace, repo)
        return isolation.discard_unused(project, "7f3a01")

    if first == "the job's":
        clean_up()  # The other one was only there while the opened one was read.
        kept = paths.set_aside_root().resolve() / "7f3a01" / "app"
        assert kept.stat().st_ino == about and (kept / "work.txt").read_text() == "the job's\n"
        assert (foreign / "mine.txt").read_text() == "only here\n"
        return
    if way == "set_aside":
        with pytest.raises(IsolationError, match="not the file that git made"):
            clean_up()
    else:
        clean_up()
    assert steps == ["check"], "nothing was moved, not even for a moment"
    assert workspace.path.stat().st_ino == about and "mine" in str(metadata.of(workspace.path))
    assert (workspace.path / "mine.txt").read_text() == "only here\n"
    # The job's own is as it was, and still on a branch.
    assert (foreign / "work.txt").read_text() == "the job's\n"
    head = git(repo, "--git-dir", str(workspace.git_dir), "symbolic-ref", "HEAD").strip()
    assert git(repo, "rev-parse", "--verify", head)


@pytest.mark.parametrize("text", ["something else\n", None])
def test_a_copy_whose_git_file_is_not_gits_stays(repo, text):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    link = workspace.path / ".git"
    link.unlink()
    if text is not None:
        link.write_text(text)
    with pytest.raises(IsolationError, match="not the file that git made"):
        isolation.set_aside(workspace, repo)
    assert workspace.path.is_dir() and not paths.set_aside_root().exists()


def test_only_the_jobs_own_unfinished_copies_are_moved(repo):
    """Others with a name that begins the same stay."""
    being_made = Path(paths.worktree_places("7f3a01")).parent
    own = being_made / ("7f3a01." + "a" * 32)
    git(repo, "worktree", "add", "-q", "-b", "retep/7f3a01", str(own))
    others = [being_made / "7f3a01.notes", being_made / ("7f3a01." + "b" * 32)]
    others[0].mkdir()
    (others[0] / "mine.txt").write_text("only here\n")
    git(repo, "worktree", "add", "-q", "-b", "somebody", str(others[1]))
    isolation.discard_unused(make_project(repo), "7f3a01")
    assert not own.exists() and (paths.set_aside_root() / "7f3a01" / "app" / ".git").exists()
    assert (others[0] / "mine.txt").read_text() == "only here\n"
    assert git(others[1], "rev-parse", "--abbrev-ref", "HEAD").strip() == "somebody"


def test_a_git_that_fails_deletes_only_the_folder_it_made(repo, monkeypatch):
    """Real git, failing after it made the folder, with things of others at every place they can know."""
    path = paths.worktree_folder("7f3a01")
    about = []
    being_made = Path(paths.worktree_places("7f3a01")).parent
    (being_made / "mine.txt").write_text("only here\n")
    names = []
    real = isolation.run_git_write

    def write(git_dir, work_tree, args, **more):
        if args[:2] == ["worktree", "add"]:
            names.append(args[-2])
            about.append(empty_with_tag(path))
            # The folder's own HEAD cannot be written.
            admin = repo / ".git" / "worktrees"
            admin.mkdir()
            admin.chmod(0o500)
            try:
                return real(git_dir, work_tree, args, **more)
            finally:
                admin.chmod(0o700)
        return real(git_dir, work_tree, args, **more)

    monkeypatch.setattr(isolation, "run_git_write", write)
    with pytest.raises(IsolationError):
        isolation.create(make_project(repo), "7f3a01", None)
    assert not Path(names[0]).exists() and len(Path(names[0]).suffix) == 33
    assert path.stat().st_ino == about[0] and "mine" in str(metadata.of(path))
    assert (being_made / "mine.txt").read_text() == "only here\n"
    assert not git(repo, "branch", "--list", "retep/7f3a01")


@pytest.mark.parametrize("name", ["a.txt", "ignored.txt"])
def test_filling_a_copy_replaces_no_file(repo, monkeypatch, name):
    commit_file(repo, "a.txt", "from git\n")
    (repo / "ignored.txt").write_text("from git\n")
    git(repo, "add", "-f", "ignored.txt")
    git(repo, "commit", "-q", "-m", "x")
    (repo / ".git" / "info" / "exclude").write_text("ignored.txt\n")
    real = isolation.run_git_write

    def write(git_dir, work_tree, args, **more):
        if args[0] == "checkout":
            (work_tree / name).write_text("only here\n")
        return real(git_dir, work_tree, args, **more)

    monkeypatch.setattr(isolation, "run_git_write", write)
    with pytest.raises(IsolationError):
        isolation.create(make_project(repo), "7f3a01", None)
    assert (paths.set_aside_root() / "7f3a01" / "app" / name).read_text() == "only here\n"


def test_an_empty_folder_that_appears_where_one_is_set_aside_is_kept(repo, monkeypatch):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    real = renames.move_new
    placed = []

    def move(source, target):
        if not placed:
            placed.append((target, empty_with_tag(target)))
        return real(source, target)

    monkeypatch.setattr(renames, "move_new", move)
    target = isolation.set_aside(workspace, repo)
    first, about = placed[0]
    assert first.stat().st_ino == about and "mine" in str(metadata.of(first))
    assert target != first and f"worktree {target}\n" in git(repo, "worktree", "list", "--porcelain")
    assert git(target, "status", "--porcelain") == ""


def test_a_move_that_git_cannot_be_told_of_is_undone(repo, monkeypatch):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    noted = (workspace.git_dir / "gitdir").read_text()

    def fail(git_dir, path):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(isolation, "_note_place", fail)
    with pytest.raises(IsolationError, match="No space left"):
        isolation.set_aside(workspace, repo)
    assert (workspace.path / ".git").exists() and (workspace.git_dir / "gitdir").read_text() == noted
    assert git(workspace.path, "status", "--porcelain") == ""

    def fail_and_block(git_dir, path):
        empty_with_tag(workspace.path)
        fail(git_dir, path)

    monkeypatch.setattr(isolation, "_note_place", fail_and_block)
    with pytest.raises(IsolationError, match="git worktree repair") as caught:
        isolation.set_aside(workspace, repo)
    kept = paths.set_aside_root().resolve() / "7f3a01" / "app"
    assert str(kept) in str(caught.value) and (kept / ".git").exists()
    assert "mine" in str(metadata.of(workspace.path))


def test_moves_replace_nothing(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    about = empty_with_tag(tmp_path / "empty")
    (tmp_path / "file").write_text("x")
    (tmp_path / "link").symlink_to("nowhere")
    for name in ("empty", "file", "link"):
        with pytest.raises(FileExistsError):
            renames.move_new(source, tmp_path / name)
    assert (tmp_path / "empty").stat().st_ino == about and source.is_dir()
    renames.move_new(source, tmp_path / "new")
    assert (tmp_path / "new").is_dir() and not source.exists()


# After a project moved


@pytest.fixture
def moved(repo):
    """A copy whose project is elsewhere now: its project, workspace and .git file."""
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    elsewhere = repo.with_name("elsewhere")
    repo.rename(elsewhere)
    project = make_project(elsewhere)
    return project, workspace, workspace.path / ".git"


def test_a_copy_follows_its_project_and_leaves_files_beside_it_alone(moved, tmp_path):
    project, workspace, link = moved
    old = link.read_text()
    victim = tmp_path / "victim"
    victim.write_text("only here\n")
    # The name that Retep used to write to.
    beside = workspace.path.with_name("7f3a01.link")
    beside.symlink_to(victim)
    after = isolation.follow_move(project, workspace)
    assert after.git_dir.is_relative_to(project.path) and link.read_text() == f"gitdir: {after.git_dir}\n"
    assert git(workspace.path, "status", "--porcelain") == ""
    assert victim.read_text() == "only here\n" and beside.readlink() == victim
    (kept,) = paths.old_links().rglob("git")
    assert kept.read_text() == old, "the old file is kept"


@pytest.mark.parametrize("what", ["text", "link", "folder", "gone"])
@pytest.mark.parametrize("moment", ["before", "between"])
def test_what_is_put_in_the_place_of_the_git_file_stays(moved, monkeypatch, tmp_path, what, moment):
    project, workspace, link = moved
    victim = tmp_path / "victim"
    victim.write_text(link.read_text())
    real = renames.swap
    calls = []

    def put():
        link.unlink()
        if what == "text":
            link.write_text("only here\n")
        elif what == "link":
            link.symlink_to(victim)  # Even to a file with the right words.
        elif what == "folder":
            link.mkdir()
            (link / "mine").write_text("only here\n")

    def swap(one, other, folder):
        if not calls and moment == "between":
            put()
        calls.append(other)
        return real(one, other, folder)

    if moment == "before":
        put()
    monkeypatch.setattr(renames, "swap", swap)
    with pytest.raises(IsolationError, match="connected to the moved project again") as caught:
        isolation.follow_move(project, workspace)
    if what != "gone":
        assert "It was left alone" in str(caught.value)
    assert len(calls) == (0 if moment == "before" else 1 if what == "gone" else 2)
    if what == "text":
        assert link.read_text() == "only here\n"
    elif what == "link":
        assert link.readlink() == victim and str(workspace.git_dir) in victim.read_text()
    elif what == "folder":
        assert (link / "mine").read_text() == "only here\n"
    else:
        assert not os.path.lexists(link)


@pytest.mark.parametrize("moment", ["before", "between"])
def test_a_link_in_the_place_of_a_copy_is_not_followed_to_its_git_file(moved, monkeypatch, tmp_path, moment):
    project, workspace, link = moved
    target = tmp_path / "target"
    target.mkdir()
    (target / ".git").write_text(link.read_text())
    text = link.read_text()
    real = renames.swap

    def exchange():
        workspace.path.rename(tmp_path / "the copy")
        workspace.path.symlink_to(target)

    def swap(one, other, folder):
        exchange()
        return real(one, other, folder)

    if moment == "before":
        exchange()
        with pytest.raises(IsolationError, match="could not be connected to the moved"):
            isolation.follow_move(project, workspace)
    else:
        monkeypatch.setattr(renames, "swap", swap)
        isolation.follow_move(project, workspace)
    assert workspace.path.readlink() == target and (target / ".git").read_text() == text


def test_a_copy_that_was_connected_already_is_fine(moved):
    """As after a Retep that ended before it could record it."""
    project, workspace, link = moved
    first = isolation.follow_move(project, workspace)
    text = link.read_text()
    assert isolation.follow_move(project, workspace) == first and link.read_text() == text


def test_what_cannot_be_put_back_is_kept_and_named(moved, monkeypatch):
    project, workspace, link = moved
    real = renames.swap
    calls = []

    def swap(one, other, folder):
        calls.append(one)
        if len(calls) == 2:
            raise OSError(5, "Input/output error")
        link.write_text("only here\n")
        return real(one, other, folder)

    monkeypatch.setattr(renames, "swap", swap)
    with pytest.raises(IsolationError, match="was changed meanwhile, and is now") as caught:
        isolation.follow_move(project, workspace)
    assert str(calls[0]) in str(caught.value) and calls[0].read_text() == "only here\n"


def test_no_code_deletes_a_folder():
    """Any that has to is a decision, not an oversight.

    There are two. The copy of a setup check, in which nobody worked, is removed by git. And the
    short temporary folder of a job is removed when its attempt ends: it holds temporary files
    only, in a place that all programs share, where nothing else of Retep's would clear it.
    """
    source = Path(isolation.__file__).parent
    found = []
    for file in sorted(source.rglob("*.py")):
        if re.search(r"rmtree|\brmdir\(|removedirs|\"worktree\", \"remove\"|\"clean\", \"-", file.read_text()):
            found.append(file.name)
        if file.name in ("isolation.py", "copies.py", "jobwork.py", "paths.py") and "os.rename(" in file.read_text():
            found.append(file.name)
    assert found == ["isolation.py", "paths.py"]
    text = (source / "isolation.py").read_text()
    assert text.count('"worktree", "remove"') == 1
    assert '"worktree", "remove"' in text.split("def delete_copy(")[1].split("\ndef ")[0]
    assert not re.search(r"rmtree|\brmdir\(|removedirs|\"clean\", \"-", text)
    # Nor does anything call it on another copy: only a check does, in one place.
    called = {}
    for file in sorted(source.rglob("*.py")):
        count = file.read_text().count("delete_copy(")
        if count:
            called[file.name] = count
    assert called == {"isolation.py": 1, "setupcheck.py": 1}

    text = (source / "paths.py").read_text()
    assert text.count("rmtree") == 1
    # Below a folder that is open already, so that nobody can exchange what is above it.
    assert "shutil.rmtree(job_id, dir_fd=above)" in text.split("def remove_short_temporary_folder(")[1].split("\ndef ")[0]
    assert not re.search(r"\brmdir\(|removedirs|os\.rename\(|\"worktree\", \"remove\"|\"clean\", \"-", text)
    # Only the runner calls it, in one place, for an attempt that is over.
    called = {}
    for file in sorted(source.rglob("*.py")):
        count = file.read_text().count("remove_short_temporary_folder")
        if count:
            called[file.name] = count
    assert called == {"paths.py": 1, "runner.py": 1}
    text = (source / "runner.py").read_text()
    assert "remove_short_temporary_folder(" in text.split("def _remove_short_folder(")[1].split("\ndef ")[0]


def test_delete_copy_takes_no_copy_of_a_job(tmp_path, retep_home):
    project = make_project(make_repo(tmp_path / "app"))
    workspace = isolation.create(project, "abc123", None)
    (workspace.path / "work").write_text("an agent's")
    with pytest.raises(isolation.IsolationError, match="not made for a setup check"):
        isolation.delete_copy(workspace, project.path)
    # Nor one that only claims to be a check's.
    claimed = replace(workspace, branch="retep/check-abc123")
    with pytest.raises(isolation.IsolationError, match="not made for a setup check"):
        isolation.delete_copy(claimed, project.path)
    assert (workspace.path / "work").read_text() == "an agent's"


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
        if isolation.CHECK_OUT[2] in command:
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
    (path,) = (paths.home() / "worktrees" / "being-made").iterdir()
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
    path = paths.worktree_folder("7f3a01")
    command = ["git", "-C", str(repo), "worktree", "add", "-b", "retep/7f3a01"]
    command.append(str(paths.new_worktree_place("7f3a01")))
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


@pytest.mark.parametrize("whose", ["Retep", "person"])
@pytest.mark.parametrize("name", ["index.lock", "HEAD.lock"])
def test_lock_of_a_git_that_still_works_is_left(repo, tmp_path, monkeypatch, name, whose):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    (workspace.path / "new.txt").write_text("x\n")
    lock = workspace.git_dir / name
    lock.touch()
    index = (workspace.git_dir / "index").read_bytes()
    monkeypatch.setattr(isolation, "GIT_SECONDS", 0.3)
    options = ["--git-dir", str(workspace.git_dir)] if whose == "Retep" else ["-C", str(workspace.path)]
    with open_git(*options) as working:
        for action in [
            lambda: isolation.commit(workspace, "Retep job 7f3a01: x"),
            lambda: isolation.write_diff(workspace, tmp_path / "diff.patch"),
        ]:
            with pytest.raises(IsolationError, match="[Tt]ry again") as caught:
                action()
            assert f"git update-ref (process {working.pid})" in str(caught.value)
            assert lock.exists() and (workspace.git_dir / "index").read_bytes() == index
    # A later call saves the work.
    created = isolation.commit(workspace, "Retep job 7f3a01: x")
    assert git(repo, "show", f"{created}:new.txt") == "x"
    assert not lock.exists()


def test_a_git_that_only_reads_holds_no_lock(repo, monkeypatch):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    (workspace.path / "new.txt").write_text("x\n")
    (workspace.git_dir / "index.lock").touch()
    monkeypatch.setattr(isolation, "GIT_SECONDS", 0)
    with open_git(cwd=workspace.path, command="cat-file --batch-check", says="HEAD"):
        assert isolation.commit(workspace, "Retep job 7f3a01: x") is not None


@pytest.mark.parametrize("ends_at, is_saved", [(10, True), (9000, False)])
def test_a_git_that_appears_during_a_wait_gets_its_own_time(repo, monkeypatch, ends_at, is_saved):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    (workspace.path / "new.txt").write_text("x\n")
    lock = workspace.common_dir / "refs" / "heads" / "retep" / "7f3a01.lock"
    lock.touch()
    began = lock.stat().st_mtime
    passed = [0.0]

    def sleep(seconds):
        passed[0] += seconds

    def running(git_dir, work_tree=None):
        return "git commit (process 7)" if 7 <= passed[0] < ends_at else None

    clock = SimpleNamespace(monotonic=lambda: passed[0], time=lambda: began + passed[0], sleep=sleep)
    monkeypatch.setattr(isolation, "time", clock)
    monkeypatch.setattr(isolation, "running_git", running)
    if is_saved:
        assert isolation.commit(workspace, "Retep job 7f3a01: x") is not None
        assert not lock.exists()
    else:
        with pytest.raises(IsolationError, match="process 7"):
            isolation.commit(workspace, "Retep job 7f3a01: x")
        assert lock.exists()
        assert 12 <= passed[0] < 13


def test_a_branch_lock_from_the_future_does_not_hold_a_copy_up(repo, monkeypatch):
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    (workspace.path / "new.txt").write_text("x\n")
    lock = workspace.common_dir / "refs" / "heads" / "retep" / "7f3a01.lock"
    lock.touch()
    os.utime(lock, (time.time() + 9000, time.time() + 9000))
    monkeypatch.setattr(isolation, "OLD_LOCK_SECONDS", 0.3)
    assert isolation.commit(workspace, "Retep job 7f3a01: x") is not None


def test_work_of_another_job_is_unreviewed_until_it_is_on_an_own_branch(repo):
    project = make_project(repo)
    first = isolation.create(project, "7f3a01", None)
    assert isolation.job_behind(repo, first.base_commit) is None
    (first.path / "new.txt").write_text("x\n")
    isolation.commit(first, "Retep job 7f3a01: x")
    second = isolation.create(project, "7f3a02", "retep/7f3a01")
    assert isolation.job_behind(repo, second.base_commit) == "7f3a01"
    git(repo, "merge", "--quiet", "retep/7f3a01")
    assert isolation.job_behind(repo, second.base_commit) is None


def test_a_commit_that_only_looks_like_a_jobs_names_no_job(repo):
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "x", "-m", "Retep job 7f3a01: x")
    git(repo, "checkout", "--quiet", "--detach")
    git(repo, "branch", "--quiet", "--force", "main", "HEAD^")
    assert isolation.job_behind(repo, isolation.start_commit(make_project(repo), None)) is None


def test_what_counts_as_own(repo):
    main = git(repo, "rev-parse", "main")
    feature = someone_elses_branch(repo)
    # Without origin/HEAD, only local branches count.
    assert isolation.is_own(repo, main)
    assert not isolation.is_own(repo, feature)
    git(repo, "tag", "v1", feature)
    git(repo, "branch", "retep/abc123", feature)
    git(repo, "branch", "retep/set-aside/abc123", feature)
    git(repo, "checkout", "--quiet", "--detach", "origin/feature")
    assert not isolation.is_own(repo, feature)

    ahead = git(repo, "commit-tree", "HEAD^{tree}", "-p", main, "-m", "Merged on GitHub")
    git(repo, "update-ref", "refs/remotes/origin/main", ahead)
    assert not isolation.is_own(repo, ahead)
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    assert isolation.is_own(repo, ahead)
    assert isolation.is_own(repo, main)
    assert not isolation.is_own(repo, feature)

    git(repo, "checkout", "--quiet", "main")
    git(repo, "merge", "--quiet", "origin/feature")
    assert isolation.is_own(repo, feature)


def test_only_a_real_origin_head_counts(repo):
    main = git(repo, "rev-parse", "main")
    feature = someone_elses_branch(repo)
    head = "refs/remotes/origin/HEAD"
    git(repo, "symbolic-ref", head, "refs/remotes/origin/gone")
    assert isolation.is_own(repo, main)
    assert not isolation.is_own(repo, feature)
    # A branch that somebody named HEAD, or HEAD/x, is not the default branch.
    git(repo, "symbolic-ref", "--delete", head)
    git(repo, "update-ref", head, feature)
    assert not isolation.is_own(repo, feature)
    git(repo, "update-ref", "-d", head)
    git(repo, "update-ref", f"{head}/x", feature)
    assert not isolation.is_own(repo, feature)


def test_a_repository_whose_branches_are_all_reteps_owns_nothing(repo):
    commit = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "--quiet", "-b", "retep/abc123")
    git(repo, "branch", "--quiet", "-D", "main")
    assert not isolation.is_own(repo, commit)


@pytest.mark.parametrize("commit", ["0" * 39 + "1", "main", "--all", "", "^" + "0" * 40, "0" * 40 + "\n"])
def test_what_git_cannot_read_is_not_judged(repo, commit):
    with pytest.raises(IsolationError):
        isolation.is_own(repo, commit)


def test_own_commits_are_known_in_a_shallow_clone(repo, tmp_path):
    commit_file(repo, "new.txt", "x\n")
    git(repo, "branch", "feature")
    git(repo, "checkout", "--quiet", "feature")
    feature = commit_file(repo, "other.txt", "x\n")
    git(repo, "checkout", "--quiet", "main")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "--quiet", "--depth=1", "--no-single-branch", repo.as_uri(), str(shallow))
    assert isolation.is_own(shallow, git(shallow, "rev-parse", "HEAD"))
    assert not isolation.is_own(shallow, feature)


def test_a_commit_that_git_was_told_to_replace_is_taken_as_it_is(repo):
    main = git(repo, "rev-parse", "main")
    feature = someone_elses_branch(repo)
    (repo / "README.md").write_text("From somebody else\n")
    git(repo, "add", "README.md")
    tree = git(repo, "write-tree")
    git(repo, "reset", "--quiet", "--hard")
    other = git(repo, "commit-tree", tree, "-p", feature, "-m", "Stands for main")
    git(repo, "replace", main, other)
    assert git(repo, "show", "main:README.md") == "From somebody else"
    assert isolation.is_own(repo, main)
    assert not isolation.is_own(repo, feature)
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    assert workspace.base_commit == main
    assert (workspace.path / "README.md").read_text() == "# app\n"
    assert isolation.commit(workspace, "Retep job 7f3a01: x") is None


def test_an_unfinished_copy_of_a_pull_request_makes_room(repo):
    project = make_project(repo)
    commit = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "From somebody else")
    git(repo, "update-ref", "refs/retep/pulls/4", commit)
    isolation.create(project, "7f3a01", "refs/retep/pulls/4")
    isolation.discard_unused(project, "7f3a01")
    assert isolation.create(project, "7f3a01", "refs/retep/pulls/4").base_commit == commit
    assert not isolation.is_own(repo, commit)


def test_the_commit_a_job_would_start_from(repo):
    project = make_project(repo)
    feature = someone_elses_branch(repo)
    for number, from_ref in enumerate([None, "main", "origin/feature"]):
        workspace = isolation.create(project, f"7f3a0{number}", from_ref)
        assert isolation.start_commit(project, from_ref) == workspace.base_commit
    assert workspace.base_commit == feature
    for from_ref in ["--all", "gone", "a\0b"]:
        with pytest.raises(IsolationError):
            isolation.start_commit(project, from_ref)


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


def test_a_copy_is_never_removed_while_another_is_made(tmp_path, monkeypatch):
    """Git reads what it notes of every worktree, and fails on one that is half there."""
    project = make_project(make_repo(tmp_path / "app"))
    checked = []
    for number in range(3):
        checked.append(isolation.create(project, f"check-00000{number}", None))
    real_write = isolation.run_git_write
    real_read = isolation.run_git
    under_way = []
    together = []

    def alone(run, args):
        under_way.append(args)
        together.append(len(under_way))
        time.sleep(0.05)
        try:
            return run()
        finally:
            under_way.remove(args)

    def write(git_dir, work_tree, args, **more):
        if args[0] == "worktree" or args[:2] == ["branch", "-m"]:
            return alone(lambda: real_write(git_dir, work_tree, args, **more), args)
        return real_write(git_dir, work_tree, args, **more)

    def read(path, args, *more, **named):
        if args[0] == "worktree":
            return alone(lambda: real_read(path, args, *more, **named), args)
        return real_read(path, args, *more, **named)

    monkeypatch.setattr(isolation, "run_git_write", write)
    monkeypatch.setattr(isolation, "run_git", read)

    def remove(workspace):
        isolation.delete_copy(workspace, project.path)
        assert isolation.delete_check_branch(workspace, project.path)

    def make(name):
        made = isolation.create(project, name, None)
        isolation.set_aside(made, project.path)
        isolation.retire_branch(made.common_dir, project.path, made.branch)

    with ThreadPoolExecutor(max_workers=6) as pool:
        waiting = []
        for workspace in checked:
            waiting.append(pool.submit(remove, workspace))
        for name in ("a1", "b2", "c3"):
            waiting.append(pool.submit(make, name))
        for one in waiting:
            one.result()
    assert len(together) == 12
    assert set(together) == {1}
    for workspace in checked:
        assert not workspace.path.exists()
