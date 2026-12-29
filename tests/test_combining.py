"""Combining the work of several copies, each with real worktrees."""

import json
import os
import shutil
import subprocess
import traceback
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import git, make_project, make_repo, open_git

from retep import gitio, isolation
from retep.isolation import IsolationError

PARENT = "7f3a01"
KEPT = "refs/retep/kept/7f3a01/"
FILES_STEP = "read-tree --reset -u"


@pytest.fixture
def repo(tmp_path):
    repo = make_repo(tmp_path / "app")
    (repo / ".gitignore").write_text(".venv/\n*.log\n")
    (repo / "shared.txt").write_text("one\ntwo\nthree\n")
    (repo / "folder").mkdir()
    (repo / "folder" / "old.txt").write_text("old\n")
    git(repo, "add", ".")
    git(repo, "commit", "--quiet", "-m", "Start")
    return repo


@pytest.fixture
def parent(repo):
    return isolation.create(make_project(repo), PARENT, None)


def write(workspace, files):
    """Write files, or delete those with None, and commit them. Return the commit."""
    for name, text in files.items():
        file = workspace.path / name
        if text is None:
            file.unlink()
        else:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
    return isolation.commit(workspace, "a piece")


def piece(repo, number, files):
    """Return the commit of a worker that wrote these files in a copy of its own."""
    return write(isolation.create(make_project(repo), f"7f3b0{number}", None), files)


def crafted(repo, base, entries):
    """Return a commit after base with these further files, which no checkout here could make."""
    lines = git(repo, "ls-tree", "-r", base).splitlines()
    for mode, text, name in entries:
        source = repo.parent / "crafted-text"
        source.write_text(text)
        blob = git(repo, "hash-object", "-w", str(source))
        lines.append(f"{mode} blob {blob}\t{name}")
    environment = {**os.environ, "GIT_INDEX_FILE": str(repo.parent / "crafted-index")}
    # As input, because git composes the accents in its arguments.
    command = ["git", "-C", str(repo), "update-index", "--index-info"]
    (repo.parent / "crafted-index").unlink(missing_ok=True)
    subprocess.run(command, input="\n".join(lines) + "\n", text=True, env=environment, check=True)
    command = ["git", "-C", str(repo), "write-tree"]
    tree = subprocess.run(command, capture_output=True, text=True, env=environment, check=True).stdout.strip()
    return git(repo, "commit-tree", tree, "-p", base, "-m", "crafted")


def refs(repo):
    return git(repo, "for-each-ref", "--format=%(refname) %(objectname)").splitlines()


def state(workspace):
    """Return all that must stay as it is when nothing is done."""
    files = {}
    for folder, _, names in os.walk(workspace.path):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as file:
                files[path] = file.read()
    index = git(workspace.path, "ls-files", "--stage")
    return files, index, refs(workspace.path)


def is_clean(workspace):
    return git(workspace.path, "status", "--porcelain") == ""


class Steps:
    """Counts what changes something while a copy is moved, and ends the process at one of them.

    The steps are every git command from the note of the move on, and the renaming and removing
    of files by Retep itself. Each can be stopped before it, in it, or after it.
    """

    def __init__(self, monkeypatch, stop=None, moment="before"):
        self.names = []
        self.stop = stop
        self.moment = moment
        self.is_moving = False
        write, replace_file, unlink = isolation.run_git_write, os.replace, Path.unlink

        def git_step(git_dir, work_tree, args, **more):
            if not self.is_moving:
                return write(git_dir, work_tree, args, **more)
            half = lambda: self.half(git_dir, work_tree, args, more)
            return self.step(" ".join(args[:3]), lambda: write(git_dir, work_tree, args, **more), half)

        def replace_step(source, target):
            self.is_moving = True
            return self.step(f"rename {Path(target).name}", lambda: replace_file(source, target))

        def unlink_step(path, missing_ok=False):
            if path.name != "retep-move":
                return unlink(path, missing_ok)
            return self.step("remove the note", lambda: unlink(path, missing_ok))

        monkeypatch.setattr(isolation, "run_git_write", git_step)
        monkeypatch.setattr(isolation.os, "replace", replace_step)
        monkeypatch.setattr(isolation.Path, "unlink", unlink_step)

    def step(self, name, act, half=None):
        self.names.append(name)
        is_here = len(self.names) - 1 == self.stop
        if is_here and self.moment == "before":
            os._exit(9)
        if is_here and self.moment == "in" and half is not None:
            half()
            os._exit(9)
        answer = act()
        if is_here:
            os._exit(9)
        return answer

    def half(self, git_dir, work_tree, args, more):
        """Leave behind what a git that was killed in the middle of this command does."""
        if args[:3] == ["read-tree", "--reset", "-u"]:
            index = more.get("index") or git_dir / "index"
            listed = subprocess.run(
                ["git", "--git-dir", str(git_dir), "diff-index", "--cached", "--raw", "--no-renames", "--abbrev=40", args[3]],
                env={**os.environ, "GIT_INDEX_FILE": str(index)}, capture_output=True, text=True, check=True,
            ).stdout.splitlines()
            index.with_name(index.name + ".lock").touch()
            wanted = []
            for line in listed:
                details, name = line.split("\t")
                # What the commit does not have is deleted first.
                if details.split()[2].strip("0") == "":
                    (work_tree / name).unlink(missing_ok=True)
                    folder = (work_tree / name).parent
                    while folder.is_dir() and not os.listdir(folder):
                        folder.rmdir()
                        folder = folder.parent
                else:
                    wanted.append((name, details.split()[2]))
            for name, blob in wanted:
                data = subprocess.run(["git", "--git-dir", str(git_dir), "cat-file", "blob", blob], capture_output=True, check=True).stdout
                (work_tree / name).unlink(missing_ok=True)
                (work_tree / name).parent.mkdir(parents=True, exist_ok=True)
                is_last = name == wanted[-1][0]
                (work_tree / name).write_bytes(data[: len(data) // 2] if is_last else data)
                if is_last or name == wanted[len(wanted) // 2][0]:
                    return
        elif args[0] == "update-ref":
            for part in args:
                if part.startswith("refs/"):
                    lock = git(work_tree, "rev-parse", "--path-format=absolute", "--git-common-dir") + f"/{part}.lock"
                    os.makedirs(os.path.dirname(lock), exist_ok=True)
                    Path(lock).touch()


def killed_at(action, stop, moment="before"):
    """Run an action in a process of its own that is killed at a step. Say whether it got there."""
    child = os.fork()
    if child == 0:
        try:
            Steps(pytest.MonkeyPatch(), stop, moment)
            action()
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    assert code in (0, 9)
    return code == 9


def steps_of(action):
    with pytest.MonkeyPatch.context() as patch:
        steps = Steps(patch)
        action()
    return steps.names


def cut_off(action, name=FILES_STEP, moment="before"):
    """Kill the process of an action at the first step with this name."""
    child = os.fork()
    if child == 0:
        try:
            patch = pytest.MonkeyPatch()
            steps = Steps(patch, None, moment)
            real = steps.step

            def step(found, act, half=None):
                if found == name and steps.stop is None:
                    steps.stop = len(steps.names)
                return real(found, act, half)

            steps.step = step
            action()
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 9


def note(workspace):
    return workspace.git_dir / "retep-move"


# Merging


def test_two_pieces_are_combined(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n", "shared.txt": "ONE\ntwo\nthree\n"})
    two = piece(repo, 2, {"two.txt": "2\n", "shared.txt": "one\ntwo\nTHREE\n", "folder/old.txt": None})
    assert isolation.merge(parent, one, "Combine one") == []
    first = isolation.tip(parent)
    assert isolation.merge(parent, two, "Combine two") == []
    second = isolation.tip(parent)
    assert (parent.path / "one.txt").read_text() == "1\n"
    assert (parent.path / "two.txt").read_text() == "2\n"
    assert (parent.path / "shared.txt").read_text() == "ONE\ntwo\nTHREE\n"
    assert not (parent.path / "folder").exists()
    # The first is a merge commit too, although the branch could have just been moved.
    assert git(repo, "log", "-1", "--format=%P|%s|%an", first) == f"{parent.base_commit} {one}|Combine one|Test"
    assert git(repo, "log", "-1", "--format=%P|%s", second) == f"{first} {two}|Combine two"
    assert git(repo, "rev-parse", "retep/7f3a01") == second
    assert is_clean(parent)
    assert isolation.commit(parent, "nothing") is None


def test_merging_again_changes_nothing(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n"})
    isolation.merge(parent, one, "Combine one")
    before = state(parent)
    assert isolation.merge(parent, one, "Combine one") == []
    assert isolation.merge(parent, parent.base_commit, "Combine the start") == []
    assert state(parent) == before


@pytest.mark.parametrize("theirs", ["changed\n", None])
def test_a_clash_names_its_files_and_changes_nothing(repo, parent, theirs):
    name = "folder/é \n2.txt"
    base = write(parent, {name: "start\n"})
    worker = isolation.create(make_project(repo), "7f3b01", base)
    change = write(worker, {name: theirs, "fine.txt": "x\n"})
    write(parent, {name: "by another\n"})
    before = state(parent)
    assert isolation.merge(parent, change, "Combine") == [name]
    assert state(parent) == before


def test_a_file_in_the_place_of_a_folder_is_named_as_it_is(repo, parent):
    write(parent, {"folder/new.txt": "x\n"})
    worker = isolation.create(make_project(repo), "7f3b01", None)
    shutil.rmtree(worker.path / "folder")
    change = write(worker, {"folder": "a file\n"})
    before = state(parent)
    assert isolation.merge(parent, change, "Combine") == ["folder"]
    assert state(parent) == before


def test_at_most_fifty_clashes_are_named(repo, parent):
    ours = {}
    theirs = {}
    for number in range(60):
        ours[f"{number}.txt"] = "ours\n"
        theirs[f"{number}.txt"] = "theirs\n"
    change = piece(repo, 1, theirs)
    write(parent, ours)
    assert len(isolation.merge(parent, change, "Combine")) == 50


def test_a_piece_without_changes_merges(repo, parent):
    # A commit of its own with the same files, so there is something to merge.
    empty = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "empty")
    assert isolation.merge(parent, empty, "Combine") == []
    assert git(repo, "log", "-1", "--format=%P", isolation.tip(parent)) == f"{parent.base_commit} {empty}"
    assert is_clean(parent)


def test_changes_that_are_not_committed_stop_a_merge(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n"})
    for way in ["edited", "deleted", "staged", "link"]:
        if way == "edited":
            (parent.path / "shared.txt").write_text("mine\n")
        elif way == "deleted":
            (parent.path / "shared.txt").unlink()
        elif way == "staged":
            (parent.path / "staged.txt").write_text("mine\n")
            git(parent.path, "add", "staged.txt")
        else:
            (parent.path / "shared.txt").unlink()
            (parent.path / "shared.txt").symlink_to("README.md")
        before = state(parent)
        with pytest.raises(IsolationError, match="not committed"):
            isolation.merge(parent, one, "Combine")
        with pytest.raises(IsolationError, match="not committed"):
            isolation.bring_to(parent, one)
        assert state(parent) == before
        git(parent.path, "reset", "--quiet", "--hard")


def test_a_copy_that_is_not_on_its_branch_is_left_alone(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n"})
    git(parent.path, "checkout", "--quiet", "--detach")
    before = state(parent)
    for action in [lambda: isolation.merge(parent, one, "x"), lambda: isolation.bring_to(parent, one)]:
        with pytest.raises(IsolationError, match="no longer on branch retep/7f3a01"):
            action()
    assert state(parent) == before


def test_a_branch_that_is_a_link_to_the_persons_moves_nothing(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n"})
    git(repo, "symbolic-ref", "refs/heads/retep/7f3a01", "refs/heads/main")
    before = refs(repo)
    with pytest.raises(IsolationError, match="no longer on branch"):
        isolation.merge(parent, one, "Combine")
    with pytest.raises(IsolationError, match="no longer on branch"):
        isolation.bring_to(parent, one)
    assert refs(repo) == before


@pytest.mark.parametrize("commit", ["main", "--all", "0" * 40])
def test_what_is_no_commit_is_refused(parent, commit):
    before = state(parent)
    with pytest.raises(IsolationError):
        isolation.merge(parent, commit, "Combine")
    with pytest.raises(IsolationError):
        isolation.bring_to(parent, commit)
    assert state(parent) == before


# Files that are in the way


@pytest.mark.parametrize("way", ["untracked", "ignored", "file for folder", "folder for file", "link", "repository"])
@pytest.mark.parametrize("kind", ["merge", "bring_to"])
def test_a_file_that_is_nowhere_else_is_never_replaced(repo, parent, tmp_path, way, kind):
    if way == "ignored":
        # Written by the worker before the name was ignored here.
        worker = isolation.create(make_project(repo), "7f3b01", None)
        change = write(worker, {".gitignore": "", "out.log": "theirs\n"})
        (parent.path / "out.log").write_text("mine\n")
    elif way == "untracked":
        change = piece(repo, 1, {"new.txt": "theirs\n"})
        (parent.path / "new.txt").write_text("mine\n")
    elif way == "file for folder":
        change = piece(repo, 1, {"new/a.txt": "theirs\n"})
        (parent.path / "new").write_text("mine\n")
    elif way == "folder for file":
        worker = isolation.create(make_project(repo), "7f3b01", None)
        shutil.rmtree(worker.path / "folder")
        change = write(worker, {"folder": "theirs\n"})
        (parent.path / "folder" / "own.log").write_text("mine\n")
    elif way == "link":
        outside = tmp_path / "outside"
        outside.mkdir()
        change = piece(repo, 1, {"new/a.txt": "theirs\n"})
        (parent.path / "new").symlink_to(outside)
    else:
        change = piece(repo, 1, {"new": "theirs\n"})
        make_repo(parent.path / "new")
    before = state(parent)
    with pytest.raises(IsolationError, match="in the way"):
        if kind == "merge":
            isolation.merge(parent, change, "Combine")
        else:
            isolation.bring_to(parent, change)
    assert state(parent) == before


def test_only_a_few_files_in_the_way_are_named(repo, parent):
    files = {}
    for number in range(9):
        files[f"{number}\x1b[31m\n.txt"] = "theirs\n"
    change = piece(repo, 1, files)
    for name in files:
        (parent.path / name).write_text("mine\n")
    with pytest.raises(IsolationError) as caught:
        isolation.merge(parent, change, "Combine")
    assert "and 6 more" in str(caught.value)
    assert str(caught.value).isprintable()


def test_a_folder_replaced_by_a_link_with_the_same_files_is_a_change(repo, parent, tmp_path):
    # Git looks through the link and finds the files unchanged.
    change = piece(repo, 1, {"folder/old.txt": "theirs\n"})
    outside = tmp_path / "outside"
    (parent.path / "folder").rename(outside)
    (parent.path / "folder").symlink_to(outside)
    with pytest.raises(IsolationError, match="not committed: folder"):
        isolation.merge(parent, change, "Combine")
    assert (parent.path / "folder").is_symlink()
    assert (outside / "old.txt").read_text() == "old\n"


def test_a_link_in_the_place_of_a_folder_is_a_change_to_every_merge(repo, parent, tmp_path):
    one = piece(repo, 1, {"one.txt": "1\n"})
    outside = tmp_path / "outside"
    shutil.copytree(parent.path / "folder", outside)
    shutil.rmtree(parent.path / "folder")
    (parent.path / "folder").symlink_to(outside)
    before = state(parent)
    with pytest.raises(IsolationError, match="not committed: folder"):
        isolation.merge(parent, one, "Combine")
    assert state(parent) == before
    assert (parent.path / "folder").is_symlink()


@pytest.mark.parametrize("way", ["--assume-unchanged", "--skip-worktree"])
def test_a_change_that_git_was_told_to_overlook_is_kept(repo, parent, way):
    change = piece(repo, 1, {"shared.txt": "theirs\n"})
    git(parent.path, "update-index", way, "shared.txt")
    (parent.path / "shared.txt").write_text("mine\n")
    before = state(parent)
    with pytest.raises(IsolationError):
        isolation.merge(parent, change, "Combine")
    assert state(parent) == before


# Links, spelling and submodules


def test_no_file_is_written_through_a_link_out_of_the_copy(repo, parent, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    linking = isolation.create(make_project(repo), "7f3b01", None)
    shutil.rmtree(linking.path / "folder")
    (linking.path / "folder").symlink_to(outside)
    link = isolation.commit(linking, "a link")
    adding = piece(repo, 2, {"folder/new.txt": "x\n"})
    assert isolation.merge(parent, link, "Combine") == []
    assert (parent.path / "folder").is_symlink()
    before = refs(repo)
    assert isolation.merge(parent, adding, "Combine") == ["folder"]
    assert refs(repo) == before
    # Here the link is there, and files take its place.
    isolation.bring_to(parent, adding)
    assert not (parent.path / "folder").is_symlink()
    assert (parent.path / "folder" / "new.txt").read_text() == "x\n"
    assert os.listdir(outside) == []


@pytest.mark.parametrize(
    "one, other",
    [("Readme.txt", "README.txt"), ("Docs/a.txt", "docs/A.txt"), ("caf\u00e9.txt", "cafe\u0301.txt")],
)
def test_names_that_are_one_file_on_a_mac_clash(repo, parent, one, other):
    first = crafted(repo, parent.base_commit, [("100644", "1\n", one)])
    second = crafted(repo, parent.base_commit, [("100644", "2\n", other)])
    assert isolation.merge(parent, first, "Combine") == []
    before = state(parent)
    assert sorted(isolation.merge(parent, second, "Combine")) == sorted([one, other])
    assert state(parent) == before


def test_a_link_and_a_folder_that_differ_in_capitals_do_not_mix(repo, parent, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    entries = [("120000", str(outside), "D"), ("100644", "x\n", "d/new.txt")]
    both = crafted(repo, parent.base_commit, entries)
    before = state(parent)
    assert isolation.merge(parent, both, "Combine") == ["D"]
    with pytest.raises(IsolationError, match="same file"):
        isolation.bring_to(parent, both)
    assert state(parent) == before
    assert os.listdir(outside) == []


def test_a_file_that_only_changes_its_capitals_is_no_trouble(repo, parent):
    worker = isolation.create(make_project(repo), "7f3b01", None)
    git(worker.path, "mv", "shared.txt", "Shared.txt")
    change = isolation.commit(worker, "a piece")
    assert isolation.merge(parent, change, "Combine") == []
    assert "Shared.txt" in os.listdir(parent.path)
    assert (parent.path / "Shared.txt").read_text() == "one\ntwo\nthree\n"
    assert is_clean(parent)


def test_a_name_that_cannot_be_written_moves_nothing(repo, parent):
    blob = git(repo, "rev-parse", "HEAD:README.md")
    for name in [b"caf\xe9.txt", b"x" * 300, b".GIT"]:
        listing = repo.parent / "listing"
        listing.write_bytes(b"100644 blob " + blob.encode() + b"\t" + name + b"\n")
        with listing.open("rb") as file:
            made = subprocess.run(["git", "-C", str(repo), "mktree"], stdin=file, capture_output=True, check=True)
        commit = git(repo, "commit-tree", made.stdout.decode().strip(), "-p", "HEAD", "-m", "odd")
        before = state(parent)
        with pytest.raises(IsolationError):
            isolation.merge(parent, commit, "Combine")
        with pytest.raises(IsolationError):
            isolation.bring_to(parent, commit)
        assert state(parent) == before


def test_a_submodule_merges_as_a_pointer(repo, tmp_path):
    marker = tmp_path / "ran"
    inner = make_repo(tmp_path / "inner")
    commits = [git(inner, "rev-parse", "HEAD")]
    for number in range(2):
        git(inner, "commit", "--quiet", "--allow-empty", "-m", str(number))
        commits.append(git(inner, "rev-parse", "HEAD"))

    def point(folder, commit):
        git(folder, "update-index", "--add", "--cacheinfo", f"160000,{commit},sub")
        git(folder, "commit", "--quiet", "-m", "Point the submodule")
        return git(folder, "rev-parse", "HEAD")

    point(repo, commits[0])
    parent = isolation.create(make_project(repo), PARENT, None)
    # As the setup of a project fills it, here with a configuration that would run a program.
    sub = parent.path / "sub"
    git(inner, "clone", "--quiet", str(inner), str(sub))
    git(sub, "config", "core.fsmonitor", f"touch '{marker}'; false")
    (sub / "local.txt").write_text("only here\n")
    newer = point(isolation.create(make_project(repo), "7f3b01", None).path, commits[1])
    other = point(isolation.create(make_project(repo), "7f3b02", None).path, commits[2])
    git(sub, "checkout", "--quiet", "--detach", commits[0])
    marker.unlink(missing_ok=True)

    assert isolation.merge(parent, newer, "Combine") == []
    assert git(repo, "rev-parse", "retep/7f3a01:sub") == commits[1]
    unrelated = git(repo, "commit-tree", f"{other}^{{tree}}", "-p", parent.base_commit, "-m", "x")
    isolation.merge(parent, unrelated, "Combine")
    isolation.bring_to(parent, parent.base_commit)
    assert (sub / "local.txt").read_text() == "only here\n"
    assert git(inner, "rev-parse", "HEAD") == commits[2]
    assert not marker.exists()


# Programs


def test_no_program_of_the_repository_runs(repo, tmp_path):
    # A new copy runs the person's own filters on the commit it starts from, so these come first.
    parent = isolation.create(make_project(repo), PARENT, None)
    worker = isolation.create(make_project(repo), "7f3b01", None)
    second = isolation.create(make_project(repo), "7f3b02", None)
    marker = tmp_path / "ran"
    program = tmp_path / "program"
    program.write_text(f"#!/bin/sh\necho ran >> '{marker}'\ncat\n")
    program.chmod(0o755)
    included = tmp_path / "included"
    # A name can hold anything, and some are only seen on Retep's branches.
    names = ["evil", "Evil Two.x=y"]
    git(repo, "config", "includeIf.onbranch:retep/**.path", str(included))
    for name in [*names, "hidden"]:
        place = str(repo / ".git" / "config") if name != "hidden" else str(included)
        git(repo, "config", "--file", place, f"merge.{name}.driver", str(program))
        for key in ["clean", "smudge", "process"]:
            git(repo, "config", "--file", place, f"filter.{name}.{key}", str(program))
        git(repo, "config", "--file", place, f"filter.{name}.required", "true")
        git(repo, "config", "--file", place, f"diff.{name}.textconv", str(program))
        git(repo, "config", "--file", place, f"diff.{name}.command", str(program))
    git(repo, "config", "merge.renormalize", "true")
    git(repo, "config", "rerere.enabled", "true")
    git(repo, "config", "commit.gpgsign", "true")
    for key in ["core.fsmonitor", "core.sshCommand", "diff.external", "gpg.program", "core.editor"]:
        git(repo, "config", key, str(program))
    git(repo, "config", "hook.evil.command", str(program))
    for name in gitio.HOOK_EVENTS:
        hook = repo / ".git" / "hooks" / name
        hook.parent.mkdir(exist_ok=True)
        shutil.copy(program, hook)
        git(repo, "config", "--add", "hook.evil.event", name)

    blocks = "a.txt merge=evil filter=evil diff=evil\nb.txt merge=hidden filter=hidden diff=hidden\n"
    ours = write(parent, {".gitattributes": blocks, "a.txt": "1\n2\n3\n", "b.txt": "1\n2\n3\n"})
    isolation.bring_to(worker, ours)
    change = write(worker, {"a.txt": "1\n2\ntheirs\n", "b.txt": "1\n2\ntheirs\n", "c.txt": "new\n"})
    every = write(worker, {".gitattributes": "* merge=evil filter=evil\n", "d.txt": "new\n"})
    write(parent, {"a.txt": "ours\n2\n3\n", "b.txt": "ours\n2\n3\n"})
    marker.unlink(missing_ok=True)

    # A plain git runs them.
    plain = ["git", "-C", str(repo), "merge-tree", "--write-tree", change, isolation.tip(parent)]
    subprocess.run(plain, capture_output=True)
    assert marker.exists()
    marker.unlink()
    assert isolation.merge(parent, change, "Combine") == ["a.txt", "b.txt"]
    isolation.bring_to(parent, change)
    assert isolation.merge(parent, every, "Combine") == []
    isolation.bring_to(parent, ours)
    assert not marker.exists()
    # merge.default lets a program take every file, whatever its attributes say.
    git(repo, "config", "merge.default", names[1])
    write(parent, {"shared.txt": "ours\ntwo\nthree\n"})
    other = write(second, {"shared.txt": "one\ntwo\ntheirs\n"})
    marker.unlink(missing_ok=True)
    assert isolation.merge(parent, other, "Combine") == ["shared.txt"]
    assert not marker.exists()


def test_a_git_that_is_too_old_is_named(repo, parent, tmp_path, monkeypatch):
    one = piece(repo, 1, {"one.txt": "1\n"})
    folder = tmp_path / "bin"
    folder.mkdir()
    program = folder / "git"
    # What git 2.37 does with the options it does not know.
    program.write_text(
        '#!/bin/sh\nfor word in "$@"; do\nif [ "$word" = merge-tree ]; then\n'
        'echo "usage: git merge-tree <base-tree> <branch1> <branch2>" >&2; exit 129\nfi\ndone\n'
        f'exec {shutil.which("git")} "$@"\n'
    )
    program.chmod(0o755)
    before = state(parent)
    with monkeypatch.context() as patch:
        patch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
        with pytest.raises(IsolationError, match="git 2.38 or newer"):
            isolation.merge(parent, one, "Combine")
    assert state(parent) == before


# Bringing a copy to a commit


def test_bringing_a_copy_forward_keeps_ignored_files(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n", "folder/old.txt": None})
    (parent.path / ".venv").mkdir()
    (parent.path / ".venv" / "marker").write_text("installed\n")
    (parent.path / "folder" / "own.log").write_text("mine\n")
    (parent.path / "notes.txt").write_text("not tracked\n")
    isolation.bring_to(parent, one)
    assert isolation.tip(parent) == one
    assert (parent.path / "one.txt").read_text() == "1\n"
    assert os.listdir(parent.path / "folder") == ["own.log"]
    assert (parent.path / ".venv" / "marker").read_text() == "installed\n"
    assert (parent.path / "notes.txt").read_text() == "not tracked\n"
    # The old tip is in the new commit, so nothing has to be kept.
    assert git(repo, "for-each-ref", "refs/retep") == ""
    before = state(parent)
    isolation.bring_to(parent, one)
    assert state(parent) == before


def test_an_old_tip_is_kept(repo, parent):
    first = write(parent, {"mine.txt": "1\n"})
    isolation.bring_to(parent, parent.base_commit)
    assert git(repo, "rev-parse", f"{KEPT}1") == first
    assert not (parent.path / "mine.txt").exists()
    second = write(parent, {"mine.txt": "2\n"})
    isolation.bring_to(parent, parent.base_commit)
    assert git(repo, "rev-parse", f"{KEPT}1", f"{KEPT}2").split() == [first, second]


def test_two_that_keep_a_tip_at_once_do_not_replace_each_other(repo, parent, monkeypatch):
    mine = write(parent, {"mine.txt": "1\n"})
    real = isolation.run_git_write
    taken = []

    def run(git_dir, work_tree, args, **more):
        if args[0] == "update-ref" and not taken:
            taken.append(True)
            git(repo, "update-ref", f"{KEPT}1", parent.base_commit)
        return real(git_dir, work_tree, args, **more)

    monkeypatch.setattr(isolation, "run_git_write", run)
    isolation.bring_to(parent, parent.base_commit)
    assert git(repo, "rev-parse", f"{KEPT}1", f"{KEPT}2").split() == [parent.base_commit, mine]
    assert isolation.tip(parent) == parent.base_commit


def test_the_persons_branches_never_move(repo, parent):
    git(repo, "tag", "mark")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "staged.txt").write_text("staged\n")
    git(repo, "add", "staged.txt")
    (repo / "README.md").write_text("edited\n")

    def persons():
        found = []
        for line in refs(repo):
            if not line.startswith(("refs/heads/retep/", "refs/retep/")):
                found.append(line)
        folder = git(repo, "status", "--porcelain"), git(repo, "symbolic-ref", "HEAD")
        return found, folder, (repo / ".git" / "index").read_bytes()

    before = persons()
    assert len(before[0]) == 3
    one = piece(repo, 1, {"README.md": "theirs\n"})
    isolation.merge(parent, one, "Combine")
    isolation.bring_to(parent, parent.base_commit)
    assert persons() == before


# Interrupted


@pytest.fixture
def quick_locks(monkeypatch):
    monkeypatch.setattr(isolation, "OLD_LOCK_SECONDS", 0)


def with_own_work(repo):
    """Return a parent copy with a commit of its own and ignored files, and that commit."""
    parent = isolation.create(make_project(repo), PARENT, None)
    mine = write(parent, {"mine.txt": "mine\n", "shared.txt": "one\ntwo\nMINE\n"})
    (parent.path / "own.log").write_text("ignored\n")
    (parent.path / "folder" / "own.log").write_text("ignored\n")
    return parent, mine


PIECE = {
    "one.txt": "1\n" * 50,
    "shared.txt": "ONE\ntwo\nthree\n",
    "folder/old.txt": None,
    "new/deep/two.txt": "2\n" * 50,
    "README.md": "# changed\n" * 50,
}


# After a step is before the next one.
@pytest.mark.parametrize("moment", ["before", "in"])
@pytest.mark.parametrize("kind", ["merge", "bring_to"])
def test_nothing_is_lost_when_it_is_killed_at_any_step(repo, quick_locks, kind, moment):
    one = piece(repo, 1, PIECE)
    parent, mine = with_own_work(repo)

    def act():
        if kind == "merge":
            assert isolation.merge(parent, one, "Combine") == []
        else:
            isolation.bring_to(parent, one)

    def begin():
        isolation.bring_to(parent, mine)
        for line in refs(repo):
            if line.startswith("refs/retep/kept/"):
                git(repo, "update-ref", "-d", line.split()[0])

    names = steps_of(act)
    assert names[0] == "rename retep-move" and names[-1] == "remove the note"
    assert names.index(FILES_STEP) < names.index("update-ref --no-deref -m")
    wanted = git(repo, "rev-parse", "retep/7f3a01^{tree}")
    for stop in range(len(names)):
        begin()
        assert killed_at(act, stop, moment), names[stop]
        # Whatever is called next, the old files are never recorded over the new.
        assert isolation.commit(parent, "x") is None, names[stop]
        assert not note(parent).exists()
        assert is_clean(parent)
        act()
        assert git(repo, "rev-parse", "retep/7f3a01^{tree}") == wanted
        assert is_clean(parent)
        assert git(repo, "for-each-ref", "--contains", mine) != ""
        assert (parent.path / "own.log").read_text() == "ignored\n"
        assert (parent.path / "folder" / "own.log").read_text() == "ignored\n"
        assert list((repo / ".git" / "refs").rglob("*.lock")) == []


# After a step is before the next one.
@pytest.mark.parametrize("moment", ["before", "in"])
def test_healing_that_is_killed_can_be_healed(repo, quick_locks, moment):
    one = piece(repo, 1, PIECE)
    parent, mine = with_own_work(repo)

    def merge():
        isolation.merge(parent, one, "Combine")

    def heal():
        assert isolation.commit(parent, "x") is None

    stop = 0
    while True:
        cut_off(merge, moment="in")
        # The note is there already, so everything counts from the first git command on.
        was_killed = killed_healing(heal, stop, moment)
        heal()
        assert isolation.tip(parent) == mine
        assert (parent.path / "shared.txt").read_text() == "one\ntwo\nMINE\n"
        assert is_clean(parent)
        if not was_killed:
            break
        stop += 1
    assert stop > 5


def killed_healing(action, stop, moment):
    def started():
        Steps(pytest.MonkeyPatch(), stop, moment).is_moving = True
        action()

    child = os.fork()
    if child == 0:
        try:
            started()
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    assert code in (0, 9)
    return code == 9


CHANGES = ["edit", "delete", "folder", "link"]


@pytest.mark.parametrize("name", ["README.md", "shared.txt", "one.txt", "folder/old.txt"])
@pytest.mark.parametrize("change", CHANGES)
def test_what_was_changed_after_a_cut_off_is_kept(repo, parent, name, change):
    # README.md is the same before and after the merge.
    one = piece(repo, 1, {"one.txt": "1\n", "shared.txt": "ONE\n", "folder/old.txt": None})
    cut_off(lambda: isolation.merge(parent, one, "Combine"), moment="after")
    file = parent.path / name
    file.parent.mkdir(exist_ok=True)
    file.unlink(missing_ok=True)
    if change == "edit":
        file.write_text("only here\n")
    elif change == "folder":
        file.mkdir()
        (file / "work.txt").write_text("only here\n")
    elif change == "link":
        file.symlink_to("elsewhere")
    before = state_of(parent)
    actions = [
        lambda: isolation.merge(parent, one, "Combine"),
        lambda: isolation.bring_to(parent, one),
        lambda: isolation.commit(parent, "x"),
    ]
    if change == "delete" and name != "README.md":
        # The merge itself deletes a file before it writes it.
        assert isolation.merge(parent, one, "Combine") == []
        assert is_clean(parent)
        return
    for action in actions:
        with pytest.raises(IsolationError, match="cut off") as caught:
            action()
        assert name in str(caught.value) and "\n" not in str(caught.value)
        assert state_of(parent) == before


def state_of(workspace):
    """Like state, for a copy with links that lead nowhere."""
    found = {}
    for place, folders, names in os.walk(workspace.path):
        for name in [*folders, *names]:
            path = Path(place) / name
            found[str(path)] = os.readlink(path) if path.is_symlink() else path.is_dir() or path.read_bytes()
    return found, git(workspace.path, "ls-files", "--stage"), refs(workspace.path), note(workspace).read_text()


def test_staged_work_after_a_cut_off_is_kept_and_undoes_nothing(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n", "shared.txt": "ONE\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"))
    (parent.path / "mine.txt").write_text("staged\n")
    git(parent.path, "add", "mine.txt")
    (parent.path / "mine.txt").write_text("later\n")
    before = state_of(parent)
    with pytest.raises(IsolationError, match="staged") as caught:
        isolation.commit(parent, "x")
    assert "nstage" not in str(caught.value)
    assert state_of(parent) == before
    git(parent.path, "reset", "--quiet")
    created = isolation.commit(parent, "x")
    assert git(repo, "show", f"{created}:mine.txt") == "later"
    assert isolation.merge(parent, one, "Combine") == []
    assert git(repo, "show", "retep/7f3a01:shared.txt") == "ONE"


@pytest.mark.parametrize("text", ["", "x" * 4096])
def test_a_half_written_file_is_no_change(repo, parent, text):
    one = piece(repo, 1, {"big.txt": "x" * 100000, "shared.txt": "x" * 100000})
    cut_off(lambda: isolation.merge(parent, one, "Combine"))
    (parent.path / "big.txt").write_text(text)
    (parent.path / "shared.txt").write_text(text)
    assert isolation.merge(parent, one, "Combine") == []
    assert is_clean(parent)


def test_healing_knows_the_line_ends_that_git_writes(repo, parent):
    start = write(parent, {".gitattributes": "*.crlf text eol=crlf\n", "a.crlf": "1\n2\n", "same.crlf": "1\n2\n"})
    worker = isolation.create(make_project(repo), "7f3b01", start)
    one = write(worker, {"a.crlf": "1\nTWO\n", "b.crlf": "1\n2\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"), "update-ref --no-deref -m")
    assert (parent.path / "a.crlf").read_bytes() == b"1\r\nTWO\r\n"
    os.utime(parent.path / "same.crlf")
    assert isolation.merge(parent, one, "Combine") == []
    assert (parent.path / "b.crlf").read_bytes() == b"1\r\n2\r\n"


@pytest.mark.parametrize("moment", ["before", "in", "after"])
def test_healing_after_the_line_end_rules_were_removed(repo, parent, quick_locks, moment):
    rules = {".gitattributes": "*.crlf text eol=crlf\n", "a.crlf": "1\n2\n", "same.crlf": "1\n2\n"}
    start = write(parent, rules)
    worker = isolation.create(make_project(repo), "7f3b01", start)
    one = write(worker, {".gitattributes": None, "a.crlf": "1\nTWO\n", "b.crlf": "1\n2\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"), moment=moment)
    isolation.heal(parent)
    assert (parent.path / "a.crlf").read_text() == "1\n2\n"
    assert is_clean(parent)
    assert isolation.merge(parent, one, "Combine") == []


def test_a_folder_that_became_a_file_and_back_is_healed(repo, parent, quick_locks):
    worker = isolation.create(make_project(repo), "7f3b01", None)
    shutil.rmtree(worker.path / "folder")
    (worker.path / "shared.txt").unlink()
    one = write(worker, {"folder": "a file\n", "shared.txt/deep.txt": "x\n"})
    for moment in ["in", "after"]:
        cut_off(lambda: isolation.merge(parent, one, "Combine"), moment=moment)
        assert isolation.commit(parent, "x") is None
        assert (parent.path / "folder" / "old.txt").read_text() == "old\n"
        assert (parent.path / "shared.txt").read_text() == "one\ntwo\nthree\n"
        assert is_clean(parent)
    assert isolation.merge(parent, one, "Combine") == []


def test_a_change_of_capitals_that_was_cut_off_is_healed(repo, parent):
    worker = isolation.create(make_project(repo), "7f3b01", None)
    git(worker.path, "mv", "shared.txt", "Shared.txt")
    one = write(worker, {"Shared.txt": "changed\n"})
    for name in [FILES_STEP, "update-ref --no-deref -m"]:
        cut_off(lambda: isolation.merge(parent, one, "Combine"), name)
        assert isolation.commit(parent, "x") is None
        assert (parent.path / "shared.txt").read_text() == "one\ntwo\nthree\n"
    assert isolation.merge(parent, one, "Combine") == []
    assert "Shared.txt" in os.listdir(parent.path)
    assert (parent.path / "Shared.txt").read_text() == "changed\n"


def test_a_branch_that_was_moved_after_a_cut_off_is_left_alone(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"), moment="after")
    git(repo, "update-ref", "refs/heads/retep/7f3a01", one)
    before = state_of(parent)
    with pytest.raises(IsolationError, match="branch was moved") as caught:
        isolation.commit(parent, "x")
    assert str(note(parent)) in str(caught.value)
    assert state_of(parent) == before


def test_a_commit_on_top_of_a_finished_merge_is_left_alone(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"), "remove the note")
    (parent.path / "one.txt").write_text("by the agent\n")
    git(parent.path, "commit", "--quiet", "-am", "the agent's own")
    own = isolation.tip(parent)
    (parent.path / "one.txt").write_text("later\n")
    created = isolation.commit(parent, "x")
    assert git(repo, "rev-parse", f"{created}^") == own
    assert git(repo, "show", f"{created}:one.txt") == "later"
    assert not note(parent).exists()


def test_a_commit_on_top_of_a_cut_off_way_back_is_not_taken_for_finished(repo, parent):
    # The aim is in every later commit here, so that alone proves nothing.
    write(parent, {"mine.txt": "1\n", "shared.txt": "mine\n"})
    cut_off(lambda: isolation.bring_to(parent, parent.base_commit), "update-ref --no-deref -m")
    git(parent.path, "commit", "--quiet", "--allow-empty", "-m", "on top")
    before = state_of(parent)
    with pytest.raises(IsolationError, match="branch was moved"):
        isolation.commit(parent, "x")
    assert state_of(parent) == before


@pytest.mark.parametrize("name", ["README.md", "shared.txt"])
def test_a_changed_permission_is_a_change(repo, parent, name):
    one = piece(repo, 1, {"one.txt": "1\n", "shared.txt": "ONE\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"))
    (parent.path / name).chmod(0o755)
    with pytest.raises(IsolationError, match=name):
        isolation.commit(parent, "x")
    assert os.access(parent.path / name, os.X_OK)


def test_healing_can_be_asked_for(repo, parent, monkeypatch):
    one = piece(repo, 1, {"one.txt": "1\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"), moment="after")
    isolation.heal(parent)
    assert is_clean(parent) and not note(parent).exists()

    def fail(*args, **more):
        raise AssertionError("nothing is to be done")

    monkeypatch.setattr(isolation, "run_git_write", fail)
    isolation.heal(parent)


def test_healing_waits_for_reteps_own_git_and_names_it(repo, parent, monkeypatch):
    one = piece(repo, 1, {"one.txt": "1\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"), moment="after")
    before = state_of(parent)
    monkeypatch.setattr(isolation, "GIT_SECONDS", 0.3)
    with open_git("-c", "a.b=c", "--git-dir", str(parent.git_dir)) as working:
        with pytest.raises(IsolationError, match="again") as caught:
            isolation.heal(parent)
        assert f"git update-ref (process {working.pid})" in str(caught.value)
        assert caught.value.passes
        assert state_of(parent) == before
    isolation.heal(parent)
    assert is_clean(parent)


def test_healing_does_not_wait_for_a_git_of_the_person(repo, parent, monkeypatch):
    one = piece(repo, 1, {"one.txt": "1\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"), moment="after")
    monkeypatch.setattr(isolation, "GIT_SECONDS", 0)
    with open_git(cwd=parent.path), open_git("-C", str(parent.path)):
        isolation.heal(parent)
    assert is_clean(parent) and not note(parent).exists()


def test_healing_does_not_follow_a_link_in_the_place_of_the_copy(repo, parent, tmp_path):
    one = piece(repo, 1, {"one.txt": "1\n"})
    cut_off(lambda: isolation.merge(parent, one, "Combine"), moment="after")
    before = state_of(parent)
    link = tmp_path / "link"
    link.symlink_to(parent.path)
    with pytest.raises(IsolationError, match="is a link") as caught:
        isolation.heal(replace(parent, path=link))
    assert not caught.value.passes
    assert state_of(parent) == before


@pytest.mark.parametrize("text", [b"\xff\xfe", b"", b"--all HEAD\n"])
def test_a_note_that_makes_no_sense_is_named(parent, text):
    note(parent).write_bytes(text)
    with pytest.raises(IsolationError) as caught:
        isolation.commit(parent, "x")
    assert str(note(parent)) in str(caught.value)
    assert note(parent).read_bytes() == text


def test_a_note_that_cannot_be_removed_does_not_undo_a_merge(repo, parent, monkeypatch):
    one = piece(repo, 1, {"one.txt": "1\n"})
    real = Path.unlink

    def unlink(path, missing_ok=False):
        if path.name == "retep-move":
            raise PermissionError("not now")
        real(path, missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink)
        assert isolation.merge(parent, one, "Combine") == []
    assert note(parent).exists()
    # The move was finished, so what is written since is ordinary work.
    created = write(parent, {"one.txt": "2\n"})
    assert git(repo, "show", f"{created}:one.txt") == "2"
    assert not note(parent).exists()


def test_a_copy_without_a_note_is_looked_at_once(repo, parent, tmp_path, monkeypatch):
    commands = []
    real = isolation.run_git_write

    def run(git_dir, work_tree, args, **more):
        commands.append(args[0])
        return real(git_dir, work_tree, args, **more)

    monkeypatch.setattr(isolation, "run_git_write", run)
    write(parent, {"one.txt": "1\n"})
    staging = ["rev-parse", "ls-files", "ls-files", "add"]
    assert commands == [*staging, "rev-parse", "rev-parse", "write-tree", "commit-tree", "update-ref"]
    commands.clear()
    isolation.write_diff(parent, tmp_path / "diff.patch")
    assert commands == [*staging, "diff-index", "diff-index"]


# What cannot be written


@pytest.mark.parametrize(
    "mode, text, name",
    [
        ("100644", "x", "new/" + "n" * 300),
        ("100644", "x", "/".join(["d" * 200] * 6)),
        ("120000", "t" * 1500, "link"),
        ("100644", "x", "new/x\u0378"),
    ],
)
def test_a_commit_that_cannot_be_written_leaves_the_copy_usable(repo, parent, mode, text, name):
    mine = write(parent, {"mine.txt": "1\n"})
    entries = [("100644", "x\n", "a.txt"), (mode, text, name), ("100644", "x\n", "z.txt")]
    bad = crafted(repo, parent.base_commit, entries)
    good = piece(repo, 1, {"one.txt": "1\n"})
    for action in [lambda: isolation.merge(parent, bad, "Combine"), lambda: isolation.bring_to(parent, bad)]:
        with pytest.raises(IsolationError) as caught:
            action()
        assert name[:20].rstrip("\u0378") in str(caught.value)
        assert str(caught.value).isprintable() and len(str(caught.value)) < 500
        assert isolation.tip(parent) == mine
        assert is_clean(parent) and not note(parent).exists()
        assert not (parent.path / "a.txt").exists()
    assert isolation.commit(parent, "x") is None
    assert isolation.merge(parent, good, "Combine") == []
    isolation.bring_to(parent, good)
    assert is_clean(parent)


def test_a_file_that_a_partial_clone_lacks_leaves_the_copy_usable(repo, tmp_path):
    git(repo, "config", "uploadpack.allowFilter", "true")
    git(repo, "checkout", "--quiet", "-b", "other")
    (repo / "far.txt").write_text("far\n")
    git(repo, "add", ".")
    git(repo, "commit", "--quiet", "-m", "far")
    far = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "--quiet", "main")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "--quiet", "--filter=blob:none", f"file://{repo}", str(clone))
    git(clone, "config", "user.name", "Test")
    git(clone, "config", "user.email", "test@example.com")
    parent = isolation.create(make_project(clone), PARENT, None)
    with pytest.raises(IsolationError, match="far.txt"):
        isolation.bring_to(parent, far)
    assert isolation.tip(parent) == parent.base_commit
    assert is_clean(parent) and not note(parent).exists()


def test_a_file_that_could_not_be_removed_does_not_come_back(repo, parent):
    one = piece(repo, 1, {"folder/old.txt": None, "one.txt": "1\n"})
    os.chmod(parent.path / "folder", 0o555)
    try:
        with pytest.raises(IsolationError, match="folder/old.txt"):
            isolation.merge(parent, one, "Combine")
        assert isolation.tip(parent) == parent.base_commit
        assert is_clean(parent) and not note(parent).exists()
        assert not (parent.path / "one.txt").exists()
    finally:
        os.chmod(parent.path / "folder", 0o755)
    assert isolation.merge(parent, one, "Combine") == []
    assert not (parent.path / "folder").exists()


def test_letters_that_only_a_mac_takes_for_the_same_lose_nothing(repo, parent):
    names = ["\ua7cc.txt", "\ua7cd.txt"]
    (parent.path / names[0]).write_text("x")
    if not (parent.path / names[1]).exists():
        pytest.skip("this system keeps them apart")
    (parent.path / names[0]).unlink()
    both = crafted(repo, parent.base_commit, [("100644", "1\n", names[0]), ("100644", "2\n", names[1])])
    before = state(parent)
    with pytest.raises(IsolationError):
        isolation.merge(parent, both, "Combine")
    assert state(parent) == before


def long_name(folder, length):
    """Return a name with which the path of a file below a folder has this many bytes."""
    rest = length - len(os.fsencode(folder)) - 1
    parts = []
    while rest > 250:
        parts.append("d" * 200)
        rest -= 201
    parts.append("f" * rest)
    return "/".join(parts)


@pytest.mark.parametrize("length", [1030, 1023, 1015])
def test_a_path_that_healing_could_not_write_is_refused_at_once(repo, parent, length):
    # Git itself writes these, because it names files relative to the copy.
    name = long_name(parent.path, length)
    change = crafted(repo, parent.base_commit, [("100644", "x\n", name)])
    before = state(parent)
    for action in [lambda: isolation.merge(parent, change, "x"), lambda: isolation.bring_to(parent, change)]:
        with pytest.raises(IsolationError, match="too long for this Mac: dddd"):
            action()
        assert state(parent) == before and not note(parent).exists()
    assert isolation.commit(parent, "x") is None


def test_the_longest_paths_that_are_let_through_can_be_healed(repo, parent):
    # The first length, from the longest down, that is not refused.
    for length in range(1023, 800, -1):
        name = long_name(parent.path, length)
        if not isolation._too_long(parent, [name]):
            break
    change = crafted(repo, parent.base_commit, [("100644", "x\n", name)])
    cut_off(lambda: isolation.merge(parent, change, "Combine"), "update-ref --no-deref -m")
    assert isolation.commit(parent, "x") is None
    assert is_clean(parent)
    assert isolation.merge(parent, change, "Combine") == []
    isolation.bring_to(parent, parent.base_commit)
    assert is_clean(parent)


def test_a_file_at_a_path_that_is_too_long_is_not_replaced(repo, parent):
    name = long_name(parent.path, 1040)
    change = crafted(repo, parent.base_commit, [("100644", "theirs\n", name)])
    folder = os.open(parent.path, os.O_RDONLY)
    try:
        parts = name.split("/")
        for part in parts[:-1]:
            os.mkdir(part, dir_fd=folder)
            inner = os.open(part, os.O_RDONLY, dir_fd=folder)
            os.close(folder)
            folder = inner
        with os.fdopen(os.open(parts[-1], os.O_CREAT | os.O_RDWR, dir_fd=folder), "w+") as file:
            file.write("mine\n")
            file.flush()
            for action in [lambda: isolation.merge(parent, change, "x"), lambda: isolation.bring_to(parent, change)]:
                with pytest.raises(IsolationError, match="too long"):
                    action()
            there = os.open(parts[-1], os.O_RDONLY, dir_fd=folder)
            assert os.read(there, 100) == b"mine\n"
            os.close(there)
    finally:
        os.close(folder)
    assert isolation.tip(parent) == parent.base_commit


def test_a_name_is_measured_as_the_system_does(parent):
    # 255 letters fit, however many bytes they are.
    fits = ["\u6f22" * 255, "n" * 255]
    for name in fits:
        (parent.path / name).touch()
    assert isolation._too_long(parent, fits) == []
    assert isolation._too_long(parent, ["a/" + "n" * 256 + "/b"]) != []


def test_a_message_that_git_cannot_take_is_an_error(repo, parent):
    one = piece(repo, 1, {"one.txt": "1\n"})
    before = state(parent)
    with pytest.raises(IsolationError):
        isolation.merge(parent, one, "a\0b")
    assert state(parent) == before


@pytest.mark.parametrize("name", ["Icon\r", "a\rb.txt", "a\r\nb.txt"])
def test_a_name_with_a_carriage_return_is_seen(repo, parent, name):
    one = piece(repo, 1, {name: "theirs\n"})
    (parent.path / name).write_text("mine\n")
    for action in [lambda: isolation.merge(parent, one, "x"), lambda: isolation.bring_to(parent, one)]:
        with pytest.raises(IsolationError, match="in the way"):
            action()
    assert (parent.path / name).read_text() == "mine\n"
    (parent.path / name).unlink()
    assert isolation.merge(parent, one, "x") == []
    assert (parent.path / name).read_text() == "theirs\n"


def test_a_filled_submodule_is_not_replaced_by_a_file(repo, tmp_path):
    inner = make_repo(tmp_path / "inner")
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{git(inner, 'rev-parse', 'HEAD')},sub")
    git(repo, "commit", "--quiet", "-m", "Add a submodule")
    parent = isolation.create(make_project(repo), PARENT, None)
    git(tmp_path, "clone", "--quiet", str(inner), str(parent.path / "sub"))
    (parent.path / "sub" / "work.txt").write_text("only here\n")
    worker = isolation.create(make_project(repo), "7f3b01", None)
    (worker.path / "sub").rmdir()
    one = write(worker, {"sub": "a file\n"})
    for action in [lambda: isolation.merge(parent, one, "x"), lambda: isolation.bring_to(parent, one)]:
        with pytest.raises(IsolationError, match="in the way"):
            action()
    assert (parent.path / "sub" / "work.txt").read_text() == "only here\n"


def test_a_branch_that_moved_meanwhile_is_not_moved(repo, parent, monkeypatch):
    one = piece(repo, 1, {"one.txt": "1\n"})
    moved = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "meanwhile")
    real = isolation.run_git_write

    def run(git_dir, work_tree, args, **more):
        if args[0] == "update-ref":
            git(repo, "update-ref", "refs/heads/retep/7f3a01", moved)
        return real(git_dir, work_tree, args, **more)

    monkeypatch.setattr(isolation, "run_git_write", run)
    for action in [lambda: isolation.merge(parent, one, "x"), lambda: isolation.bring_to(parent, one)]:
        git(repo, "update-ref", "refs/heads/retep/7f3a01", parent.base_commit)
        with pytest.raises(IsolationError):
            action()
        assert isolation.tip(parent) == moved
        assert git(repo, "for-each-ref", "refs/retep") == ""
        assert not (parent.path / "one.txt").exists()


def test_locks_of_a_killed_git_do_not_stop_it(repo, parent):
    mine = write(parent, {"mine.txt": "1\n"})
    common = parent.common_dir / "refs"
    locks = [
        common / "heads" / "retep" / "7f3a01.lock",
        common / "retep" / "kept" / "7f3a01" / "1.lock",
    ]
    for lock in locks:
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.touch()
        os.utime(lock, (1, 1))
    (parent.git_dir / "index.lock").touch()
    # The person's own, which nothing here needs.
    (parent.common_dir / "packed-refs.lock").touch()
    isolation.bring_to(parent, parent.base_commit)
    assert git(repo, "rev-parse", f"{KEPT}1") == mine


def test_a_replaced_git_file_or_folder_leads_nowhere_else(repo, parent, tmp_path):
    one = piece(repo, 1, {"one.txt": "1\n"})
    other = make_repo(tmp_path / "other")
    before = refs(other)
    (parent.path / ".git").write_text(f"gitdir: {other / '.git'}\n")
    assert isolation.merge(parent, one, "Combine") == []
    assert refs(other) == before and git(repo, "rev-parse", "retep/7f3a01") == isolation.tip(parent)
    link = tmp_path / "link"
    link.symlink_to(parent.path)
    with pytest.raises(IsolationError):
        isolation.bring_to(replace(parent, path=link), parent.base_commit)


# After setup


def test_what_setup_did_is_moved_aside_and_nothing_is_lost(repo, parent, tmp_path):
    commit = piece(repo, 1, {"one.txt": "1\n", "shared.txt": "ONE\ntwo\nthree\n"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "old.txt").write_text("not the copy's\n")
    copy = parent.path
    (copy / "shared.txt").write_text("by setup\n")
    git(copy, "add", "shared.txt")
    (copy / "one.txt").write_text("by setup too\n")
    (copy / "staged.txt").write_text("staged\n")
    git(copy, "add", "staged.txt")
    (copy / ".venv").mkdir()
    (copy / ".venv" / "installed").touch()
    (copy / "folder" / "old.txt").unlink()
    (copy / "folder").rmdir()
    (copy / "folder").symlink_to(outside)
    aside = tmp_path / "aside"
    aside.mkdir()
    isolation.bring_after_setup(parent, commit, aside)
    assert isolation.tip(parent) == commit
    assert git(copy, "status", "--porcelain") == "?? staged.txt"
    assert (copy / "staged.txt").read_text() == "staged\n"
    assert (copy / ".venv" / "installed").exists()
    assert (copy / "folder" / "old.txt").read_text() == "old\n"
    # Nothing was written or moved through the link.
    assert (outside / "old.txt").read_text() == "not the copy's\n"
    kept = {}
    for file in aside.glob("changed-by-setup.*/*"):
        kept[file.name] = file
    assert sorted(kept) == ["folder", "one.txt", "shared.txt"]
    assert kept["folder"].is_symlink()
    assert kept["one.txt"].read_text() == "by setup too\n"
    assert kept["shared.txt"].read_text() == "by setup\n"


def test_after_a_setup_that_changed_nothing_nothing_is_put_aside(repo, parent, tmp_path):
    commit = piece(repo, 1, {"one.txt": "1\n"})
    aside = tmp_path / "aside"
    aside.mkdir()
    isolation.bring_after_setup(parent, commit, aside)
    isolation.bring_after_setup(parent, commit, aside)
    assert isolation.tip(parent) == commit and is_clean(parent)
    assert list(aside.iterdir()) == []


def test_a_commit_that_setup_made_is_kept(repo, parent, tmp_path):
    git(parent.path, "commit", "--quiet", "--allow-empty", "-m", "By setup")
    made = isolation.tip(parent)
    isolation.bring_after_setup(parent, parent.base_commit, tmp_path)
    assert isolation.tip(parent) == parent.base_commit
    assert git(repo, "rev-parse", f"{KEPT}1") == made


def test_a_copy_is_at_its_base_only_with_every_tracked_file(repo, parent):
    (parent.path / "untracked.txt").touch()
    isolation.check_at_base(parent)
    (parent.path / "shared.txt").write_text("other\n")
    with pytest.raises(IsolationError, match="not committed: shared.txt"):
        isolation.check_at_base(parent)
    git(parent.path, "add", "shared.txt")
    with pytest.raises(IsolationError, match="staged changes"):
        isolation.check_at_base(parent)
    git(parent.path, "commit", "--quiet", "-m", "By setup")
    with pytest.raises(IsolationError, match="The copy is at commit"):
        isolation.check_at_base(parent)


def test_a_workspace_survives_being_saved_as_text(parent):
    assert isolation.from_text(json.loads(json.dumps(isolation.as_text(parent)))) == parent


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_a_file_that_git_overlooks_is_not_taken_for_the_base(parent, flag):
    git(parent.path, "update-index", flag, "shared.txt")
    (parent.path / "shared.txt").write_text("other\n")
    with pytest.raises(IsolationError, match="shared.txt"):
        isolation.check_at_base(parent)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_after_setup_git_overlooks_nothing(repo, parent, tmp_path, flag):
    git(parent.path, "update-index", flag, "shared.txt")
    (parent.path / "shared.txt").write_text("by setup\n")
    isolation.bring_after_setup(parent, parent.base_commit, tmp_path)
    isolation.check_at_base(parent)
    assert (parent.path / "shared.txt").read_text() == "one\ntwo\nthree\n"
    (kept,) = tmp_path.glob("changed-by-setup.*/shared.txt")
    assert kept.read_text() == "by setup\n"


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_what_setup_staged_and_then_had_git_overlook_is_moved_aside(repo, parent, tmp_path, flag):
    copy = parent.path
    (copy / "shared.txt").write_text("staged\n")
    git(copy, "add", "shared.txt")
    git(copy, "update-index", flag, "shared.txt")
    (copy / "shared.txt").write_text("changed again\n")
    commit = piece(repo, 1, {"shared.txt": "ONE\n"})
    isolation.bring_after_setup(parent, commit, tmp_path)
    assert isolation.tip(parent) == commit and is_clean(parent)
    assert (copy / "shared.txt").read_text() == "ONE\n"
    (kept,) = tmp_path.glob("changed-by-setup.*/shared.txt")
    assert kept.read_text() == "changed again\n"


def test_a_sparse_copy_stays_sparse(repo, parent, tmp_path):
    git(parent.path, "sparse-checkout", "set", "--no-cone", "/shared.txt")
    assert not (parent.path / "folder").exists()
    isolation.check_at_base(parent)
    commit = piece(repo, 1, {"shared.txt": "ONE\n", "folder/old.txt": "new\n"})
    isolation.bring_after_setup(parent, commit, tmp_path)
    assert (parent.path / "shared.txt").read_text() == "ONE\n"
    assert not (parent.path / "folder").exists()
    assert is_clean(parent)


def left_by_an_agent(copy):
    """Change a tracked file, delete one, and make others."""
    (copy / "shared.txt").write_text("spoilt\n")
    (copy / "folder" / "old.txt").unlink()
    (copy / "scratch.txt").write_text("a try\n")
    (copy / "made.txt").write_text("changed\n")
    (copy / "more").mkdir()
    (copy / "more" / "notes.txt").write_text("notes\n")


@pytest.mark.parametrize("how", ["files", "staged", "commit", "branch", "detached"])
def test_all_that_a_dropped_agent_left_is_moved_out_of_the_way(repo, parent, tmp_path, how):
    commit = piece(repo, 1, {"one.txt": "1\n"})
    copy = parent.path
    (copy / "made.txt").write_text("by setup\n")
    (copy / "kept.txt").write_text("by setup\n")
    made = isolation.untracked(parent)
    (copy / "run.log").touch()
    if how == "branch":
        git(copy, "switch", "--quiet", "-c", "other")
    if how == "detached":
        git(copy, "checkout", "--quiet", "--detach")
    left_by_an_agent(copy)
    if how != "files":
        git(copy, "add", ".")
    own = None
    if how in ("commit", "branch", "detached"):
        git(copy, "commit", "--quiet", "-m", "Mine")
        own = git(copy, "rev-parse", "HEAD")
    aside = tmp_path / "aside"
    aside.mkdir()
    for _ in range(2):  # Retep may have ended before it noted the first time.
        isolation.bring_back(parent, commit, made, aside)
        assert isolation.tip(parent) == commit
        assert git(copy, "symbolic-ref", "--short", "HEAD") == parent.branch
        assert (copy / "shared.txt").read_text() == "one\ntwo\nthree\n"
        assert (copy / "one.txt").exists() and (copy / "folder" / "old.txt").exists()
        assert not (copy / "scratch.txt").exists() and not (copy / "more" / "notes.txt").exists()
        assert (copy / "run.log").exists(), "ignored files say nothing of the work"
    if own is None:
        assert (copy / "kept.txt").read_text() == "by setup\n"
        moved = {}
        for file in aside.glob("changed-by-agent.*/**/*"):
            if file.is_file():
                moved[file.name] = file.read_text()
        assert moved == {"shared.txt": "spoilt\n", "scratch.txt": "a try\n", "made.txt": "changed\n", "notes.txt": "notes\n"}
    else:
        assert own in " ".join(refs(repo)), "its commits are kept"


def test_a_repository_that_a_dropped_agent_made_is_moved_whole(repo, parent, tmp_path):
    make_repo(parent.path / "inner")
    aside = tmp_path / "aside"
    aside.mkdir()
    isolation.bring_back(parent, parent.base_commit, {}, aside)
    assert not (parent.path / "inner").exists() and is_clean(parent)
    (inner,) = aside.glob("changed-by-agent.*/inner")
    assert (inner / ".git").is_dir()


def test_what_the_agents_own_gitignore_hid_is_moved_too(repo, parent, tmp_path):
    copy = parent.path
    commit = piece(repo, 1, {"one.txt": "1\n"})
    (copy / ".gitignore").write_text(".venv/\n*.log\nhidden.txt\n")
    (copy / "hidden.txt").write_text("a try\n")
    make_repo(copy / "inner")
    git(copy, "add", ".")
    git(copy, "commit", "--quiet", "-m", "Mine")
    aside = tmp_path / "aside"
    aside.mkdir()
    isolation.bring_back(parent, commit, {}, aside)
    assert isolation.tip(parent) == commit and is_clean(parent)
    assert not (copy / "hidden.txt").exists() and not (copy / "inner").exists()
    (hidden,) = aside.glob("changed-by-agent.*/hidden.txt")
    (inner,) = aside.glob("changed-by-agent.*/inner/.git")
    assert hidden.read_text() == "a try\n" and inner.is_dir()


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
@pytest.mark.parametrize("how", ["files", "staged", "commit", "branch", "deleted"])
def test_what_git_was_told_to_overlook_is_brought_back(repo, parent, tmp_path, flag, how):
    copy = parent.path
    if how == "branch":
        git(copy, "switch", "--quiet", "-c", "other")
    if how in ("staged", "commit", "branch"):
        (copy / "shared.txt").write_text("mine\n")
        git(copy, "add", "shared.txt")
    if how in ("commit", "branch"):
        git(copy, "commit", "--quiet", "-m", "Mine")
    git(copy, "update-index", flag, "shared.txt")
    if how == "deleted":
        (copy / "shared.txt").unlink()
    else:
        (copy / "shared.txt").write_text("spoilt\n")
    commit = piece(repo, 1, {"shared.txt": "ONE\n"})
    isolation.bring_back(parent, commit, {}, tmp_path)
    assert isolation.tip(parent) == commit and is_clean(parent)
    assert (copy / "shared.txt").read_text() == "ONE\n"
