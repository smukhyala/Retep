"""Gives each job its own copy of a project, and collects what changed in it."""

import errno
import hashlib
import os
import re
import secrets
import shlex
import shutil
import stat
import tempfile
import threading
import time
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import psutil

from retep import paths, renames
from retep.gitio import (
    CHECK_OUT,
    GitError,
    end_worktree_add,
    merge_trees,
    run_git,
    run_git_write,
    running_git,
)
from retep.models import PULL_REFS, Project
from retep.redact import redact

STATUS_SECONDS = 60
OWN_SECONDS = 30  # to look through the history of all branches
COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# The ID of a setup check's copy. No job can have one, because those are hexadecimal digits.
CHECK_ID = re.compile(r"check-[0-9a-f]+")
REMOTE_BRANCHES = "refs/remotes/origin/"
DEFAULT_BRANCH = "refs/remotes/origin/HEAD"
GITLINK_MODE = "160000"
# Old tips of branches that were brought to another commit: <name>/<number>.
KEPT_REFS = "refs/retep/kept/"
# In the copy's own git data while its files and branch are moved: "<old commit> <new commit>".
MOVE_NOTE = "retep-move"
# What macOS takes: bytes of a full path, with some to spare, and letters of each name in it.
LONGEST_PATH = 1023 - 16
LONGEST_NAME = 255
COMPARING = "retep-"  # begins the name of the folder that _unlike writes to
MOST_CLASHES = 50
MOST_NAMED = 3  # files in an error
MOST_SHOWN = 200  # characters of what an agent or git wrote, in an error
SMALL = 65536  # bytes, far more than a .git file has
# Git holds the lock of a branch only for a moment. An older one was left behind.
OLD_LOCK_SECONDS = 10
# To wait for a git that is working in a copy. The runner has one thread for all jobs.
GIT_SECONDS = 5
# By repository. While git adds or lists worktrees it reads the data of them all, and fails on
# one that another git has only half made or half removed.
_worktree_locks: dict[Path, threading.RLock] = {}


class IsolationError(Exception):
    """A copy cannot be made or used. The message is one line, fit to show."""

    # Whether the same may work a little later, because all that is wrong is that a git still runs.
    passes = False


class NoCommit(IsolationError):
    """The repository has no commit yet, so there is nothing to start from."""


class WorktreesBusy(IsolationError):
    """Another copy of the project is being made or deleted. Nothing was done, so try again."""


@dataclass
class Workspace:
    """A job's worktree. Every field is also saved on the Job, under the name given here.

    The caller restores it from there, never from files in the worktree, which the agent
    may have replaced.
    """

    path: Path  # Job.worktree
    branch: str
    base_ref: str
    base_commit: str
    common_dir: Path
    git_dir: Path  # the worktree's own git data, inside common_dir
    uncommitted: int  # changes in the main folder that are not in the copy


@dataclass
class Start:
    """Where a job starts. Every field is also saved on the Job, under the same name."""

    base_ref: str
    base_commit: str
    uncommitted: int  # as in Workspace


def as_text(workspace: Workspace) -> dict:
    """Return a workspace as JSON can hold it."""
    saved = asdict(workspace)
    for name in ("path", "common_dir", "git_dir"):
        saved[name] = str(saved[name])
    return saved


def from_text(saved: dict) -> Workspace:
    """Return the workspace that as_text was given."""
    fields = dict(saved)
    for name in ("path", "common_dir", "git_dir"):
        fields[name] = Path(fields[name])
    return Workspace(**fields)


def create(
    project: Project, job_id: str, from_ref: str | None, seconds: float = -1, start: Start | None = None
) -> Workspace:
    """Add a worktree on branch retep/<job_id>, or raise IsolationError.

    With start, which find_start returned earlier, the copy is of that commit, whatever from_ref
    and the project's folder lead to by now.

    That is WorktreesBusy if another copy keeps this one waiting longer than seconds. By default,
    it waits as long as it takes.
    """
    try:
        common_dir = _common_dir(project)
        with _worktrees_of(common_dir, seconds):
            pass  # So that whoever tries again and again does not do all the rest each time.
        if start is None:
            start = _start(project, from_ref)
        else:
            _check_is_there(project, start.base_commit)
        branch = f"retep/{job_id}"
        if run_git(project.path, ["for-each-ref", f"refs/heads/{branch}"]):
            raise IsolationError(f"Branch {branch} already exists.")
        path = paths.worktree_folder(job_id)
        if os.path.lexists(path):
            raise _in_the_way(path)
        making = paths.new_worktree_place(job_id)
        try:
            # Without the files at first: a git that fails here deletes the folder.
            args = ["worktree", "add", "--quiet", "--no-track", "--no-checkout", "-b", branch]
            args.extend([str(making), start.base_commit])
            with _worktrees_of(common_dir, seconds):
                run_git_write(common_dir, project.path, args, as_stored=True)
            making.chmod(0o700)
            git_dir = Path(_line(making, ["rev-parse", "--absolute-git-dir"]))
            run_git_write(git_dir, making, [*CHECK_OUT, branch, "--"], filters=True, as_stored=True)
            _settle(git_dir, making)
            try:
                renames.move_new(making, path)
            except FileExistsError as error:
                raise _in_the_way(path) from error
            _note_place(git_dir, path)
        except (GitError, OSError, IsolationError):
            _put_leftovers_away(common_dir, project.path, path, branch, start.base_commit)
            raise
    except (GitError, OSError, ValueError) as error:
        raise IsolationError(f"A copy of {project.name} could not be made: {error}") from error
    return Workspace(
        path=path,
        branch=branch,
        base_ref=start.base_ref,
        base_commit=start.base_commit,
        common_dir=common_dir,
        git_dir=git_dir,
        uncommitted=start.uncommitted,
    )


@contextmanager
def _worktrees_of(common_dir: Path, seconds: float = -1) -> Iterator[None]:
    """Hold a repository's list of worktrees for as long as git reads or changes it.

    Raises WorktreesBusy if somebody else does for longer than seconds, unless that is -1.
    """
    lock = _worktree_locks.setdefault(common_dir, threading.RLock())
    if not lock.acquire(timeout=seconds):
        raise WorktreesBusy("Another copy of the project is being made or deleted.")
    try:
        yield
    finally:
        lock.release()


def discard_unused(
    project: Project, job_id: str, seconds: float = -1, start: Start | None = None
) -> None:
    """Make room after a create that Retep did not live to record, so its copy can be made again.

    Nobody should have used that copy, but nothing proves it, so its folder is set aside.
    A branch with commits that are nowhere else is no such copy, and raises IsolationError. Only
    the commit of start may be nowhere else: the person may have deleted its branch since.
    seconds and start are as for create.
    """
    branch = f"retep/{job_id}"
    ref = f"refs/heads/{branch}"
    try:
        common_dir = _common_dir(project)
        path = paths.worktree_folder(job_id)
        # It may have outlived Retep. It would make the branch, or write files, later on.
        end_worktree_add(paths.worktree_places(job_id))
        if not run_git(project.path, ["for-each-ref", ref]):
            return  # Git makes the branch first, so there is nothing else.
        tip = _line(project.path, ["rev-parse", "--verify", ref])
        others = [f"--exclude={branch}", "--branches", "--tags", "--remotes", f"--glob={PULL_REFS}*", "HEAD"]
        is_start = start is not None and tip == start.base_commit
        if not is_start and run_git(project.path, ["rev-list", "--max-count=1", tip, "--not", *others]):
            raise IsolationError(f"Branch {branch} already exists.")
        with _worktrees_of(common_dir, seconds):
            _put_leftovers_away(common_dir, project.path, path, branch, tip)
    except (GitError, OSError, ValueError) as error:
        raise IsolationError(f"An unfinished copy could not be removed: {error}") from error


def new_check_id() -> str:
    """Return the ID under which create makes a copy that delete_copy will take."""
    return f"check-{secrets.token_hex(3)}"


def delete_copy(workspace: Workspace, main: Path) -> None:
    """Delete a copy in which no agent and no person worked, or raise IsolationError.

    For the check of a setup command alone: its copy holds the checked-out commit and what
    setup made, which can be gigabytes. The branch stays, for discard_unused. Git deletes
    the folder and what it notes about it, of this one worktree, and follows no link in it.
    It would go into a mounted volume and delete its files, so with one inside nothing is done.
    Every process that could mount one must have ended before this is called.
    """
    name = workspace.path.name
    try:
        is_checks = CHECK_ID.fullmatch(name) is not None and workspace.branch == f"retep/{name}"
        if not is_checks or workspace.path != paths.worktree_folder(name):
            raise IsolationError(f"{workspace.path} was not made for a setup check, so it is not deleted.")
        # A link at the copy's place, or anything but the worktree made there, is left alone.
        with _opened(workspace.path) as folder:
            if _plain_text(".git", folder) != f"gitdir: {workspace.git_dir}\n":
                raise IsolationError(f"{workspace.path / '.git'} is not the file that git made for it")
        # Said here, because git's own refusal tells how to force it.
        if (workspace.git_dir / "locked").exists():
            raise IsolationError("somebody locked it with git worktree lock")
        args = ["worktree", "remove", "--force", str(workspace.path)]
        if mounts_in(workspace.path):
            raise IsolationError("A volume is mounted in the copy, and deleting would empty it.")
        # Git deletes the files and its notes in one command, so the files are waited for too.
        with _worktrees_of(workspace.common_dir):
            run_git_write(workspace.common_dir, main, args)
    except (GitError, OSError, RuntimeError) as error:
        raise IsolationError(str(error)) from error


def delete_check_branch(workspace: Workspace, main: Path) -> bool:
    """Delete the branch of a check's copy that is gone, and say whether it could be.

    For a branch that discard_unused refuses, because its commit is on no other one: the person
    amended theirs during the check. Only while it is where the copy began: then it holds
    nothing that setup made, and git deletes it only if it still is.
    """
    name = workspace.path.name
    if CHECK_ID.fullmatch(name) is None or workspace.branch != f"retep/{name}":
        return False
    ref = f"refs/heads/{workspace.branch}"
    try:
        if _has_worktree(workspace.common_dir, main, ref):
            return False
        args = ["update-ref", "--no-deref", "-d", ref, workspace.base_commit]
        run_git_write(workspace.common_dir, main, args)
    except (GitError, OSError):
        return False
    return True


def _has_worktree(common_dir: Path, main: Path, ref: str) -> bool:
    """Say whether a branch, given with its full name, is checked out in any worktree."""
    with _worktrees_of(common_dir):
        return f"\0branch {ref}\0" in run_git(main, ["worktree", "list", "--porcelain", "-z"])


def mounts_in(folder: Path) -> list[Path]:
    """Return where volumes are mounted at or below a folder, or raise IsolationError if unknown."""
    unread = "The list of mounted volumes could not be read"
    try:
        partitions = psutil.disk_partitions(all=True)
        # A list without even the system's own volume is no list.
        if not partitions:
            raise IsolationError(f"{unread}.")
        inside = paths.true_path(folder)
        found = []
        for partition in partitions:
            at = paths.true_path(Path(partition.mountpoint))
            if paths.is_inside(at, inside) and at not in found:
                found.append(at)
        return found
    except (OSError, RuntimeError, psutil.Error, SystemError) as error:
        raise IsolationError(f"{unread}: {error}") from error


def lost_git_data(workspace: Workspace, project_name: str) -> IsolationError:
    """Return the error for a worktree whose repository is no longer where it was."""
    return IsolationError(
        f"The git data of this job is gone from {workspace.common_dir}. If the project was"
        f" moved, run: retep projects relink {shlex.quote(project_name)} <new folder>"
    )


def follow_move(project: Project, workspace: Workspace) -> Workspace:
    """Return the workspace with the git data at the place its project was moved to.

    Git keeps full paths on both sides, so neither the job nor git finds the other any more.
    """
    lost = lost_git_data(workspace, project.name)
    try:
        common_dir = _common_dir(project)
        git_dir = common_dir / "worktrees" / workspace.git_dir.name
        # Git notes there whose data it is.
        noted = (git_dir / "gitdir").read_text(encoding="utf-8").strip()
    except (GitError, IsolationError, OSError, ValueError) as error:
        raise lost from error
    link = workspace.path / ".git"
    if noted != str(link):
        raise lost
    try:
        with _opened(workspace.path) as folder:
            _connect(link, folder, workspace.git_dir, git_dir)
    except OSError as error:
        raise IsolationError(
            # The way out comes first, because a job keeps only the start of a long error.
            "No agent was started, because the copy could not be connected to the moved project again."
            f" To go on from its commits: retep run {shlex.quote(project.name)} <task> --from"
            f" {workspace.branch}. The reason: {error}"
        ) from error
    return replace(workspace, common_dir=common_dir, git_dir=git_dir)


def _connect(link: Path, folder: int, old: Path, new: Path) -> None:
    """Let a worktree's .git file name the new place of its git data.

    Raises OSError unless it does then. Only the file that git made is exchanged. Anything else
    stays. That is one step, and what comes out is looked at then, so nothing that was put
    there meanwhile is lost. The old file is kept.
    """
    found = _plain_text(".git", folder)
    if found == f"gitdir: {new}\n":
        return  # Done before, by a Retep that did not live to record it.
    if found != f"gitdir: {old}\n":
        raise OSError("its .git is not the file that git made. It was left alone")
    # Beside the copy, because the project may be on another disk. Nobody else knows the name.
    spare = Path(tempfile.mkdtemp(prefix=link.parent.name + ".", dir=paths.old_links())) / "git"
    with open(spare, "x", encoding="utf-8") as file:
        file.write(f"gitdir: {new}\n")
    os.chmod(spare, 0o644)
    renames.swap(spare, ".git", folder)
    if _plain_text(spare) != f"gitdir: {old}\n":
        try:
            renames.swap(spare, ".git", folder)
        except OSError as error:
            raise OSError(f"{link} was changed meanwhile, and is now {spare}: {error}") from error
        raise OSError("its .git was changed meanwhile. It was left alone")


@contextmanager
def _opened(path: Path) -> Iterator[int]:
    """Open a folder, but not through a link, for as long as something is done with it.

    What is asked of the opened folder is about that one, whatever is at its path by then. And
    while it is open, the system gives its number to no other.
    """
    folder = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        yield folder
    finally:
        os.close(folder)


def _plain_text(file: Path | str, folder: int | None = None) -> str | None:
    """Return the text of a small ordinary file, or None if it is anything else, such as a link."""
    try:
        opened = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(opened).st_mode):
            return None
        return os.read(opened, SMALL).decode("utf-8", "replace")
    finally:
        os.close(opened)


def set_aside(workspace: Workspace, main: Path) -> Path:
    """Move a job's worktree out of the way and return its new place, or raise IsolationError.

    Retep deletes no worktree of a job. Between looking into a folder and deleting it, a
    program could still write there, and no system call does both at once. Moving it is one
    step that loses nothing: what is written at that moment goes along. Git still knows the
    worktree, with all it notes about it, until the person deletes the folder.
    """
    if (workspace.git_dir / "locked").exists():
        raise IsolationError("somebody locked it with git worktree lock")
    try:
        # As with git worktree move, which would replace an empty folder at the new place.
        if (workspace.git_dir / "modules").exists() or _has_submodules(workspace, main):
            raise IsolationError("it has git submodules, which cannot be moved")
        with _opened(workspace.path) as folder:
            if _plain_text(".git", folder) != f"gitdir: {workspace.git_dir}\n":
                raise IsolationError(f"{workspace.path / '.git'} is not the file that git made for it")
            target = _to_set_aside(workspace.path, folder, main)
    except (GitError, OSError) as error:
        raise IsolationError(f"it could not be moved: {error}") from error
    try:
        _note_place(workspace.git_dir, target)
    except OSError as error:
        try:
            renames.move_new(target, workspace.path)
        except OSError:
            raise IsolationError(
                f"it was moved to {target}, but git could not be told: {error}. Nothing is lost."
                f" Run: git worktree repair {shlex.quote(str(target))}"
            ) from error
        raise IsolationError(f"git could not be told its new place: {error}") from error
    return target


def _has_submodules(workspace: Workspace, main: Path) -> bool:
    # Only the index is read, so git needs no path to the worktree.
    for entry in run_git_write(workspace.git_dir, main, ["ls-files", "--stage", "-z"]).split("\0"):
        if entry.startswith(GITLINK_MODE):
            return True
    return False


def retire_branch(common_dir: Path, main: Path, branch: str) -> str:
    """Rename a discarded job's branch, so that no commit is lost, and return its new name."""
    base = f"retep/{paths.SET_ASIDE}/{branch.removeprefix('retep/')}"
    number = 1
    while True:
        name = base if number == 1 else f"{base}.{number}"
        if not run_git(main, ["for-each-ref", f"refs/heads/{name}"]):
            # Also for a worktree on it. Unlike -M, this refuses a name that was taken meanwhile.
            with _worktrees_of(common_dir):
                run_git_write(common_dir, main, ["branch", "-m", branch, name])
            return name
        number += 1


def _to_set_aside(path: Path, folder: int, main: Path) -> Path:
    """Move a folder to a new place below set_aside_root in one step, and return it.

    folder is the one that was opened there and found to be the job's. If anything else is at
    path by now, that is put back, or named if it cannot be, and OSError is raised.
    """
    while True:
        target = paths.new_set_aside_folder(path.name.split(".")[0]) / main.name
        try:
            renames.move_new(path, target)
            break
        except FileExistsError:
            continue  # Somebody put something there just now. The next folder has another name.
    if os.path.samestat(os.fstat(folder), target.lstat()):
        return target
    try:
        renames.move_new(target, path)
    except OSError as error:
        raise OSError(f"something else came to {path} meanwhile, and is now {target}: {error}") from error
    raise OSError(f"something else came to {path} meanwhile. It was left alone")


def _note_place(git_dir: Path, path: Path) -> None:
    """Tell git where a worktree is after a move, as gitrepository-layout(5) says to."""
    note = git_dir / f"gitdir.{secrets.token_hex(8)}"
    with open(note, "x", encoding="utf-8") as file:
        file.write(f"{path / '.git'}\n")
    os.replace(note, git_dir / "gitdir")


def tracked_files(workspace: Workspace) -> list[str]:
    """Return the names of the files that came with the copy."""
    names = []
    for name in _read(workspace, ["ls-files", "-z"]).split("\0"):
        if name:
            names.append(name)
    return names


def find_start(project: Project, from_ref: str | None) -> Start:
    """Return where a job would start now, or raise IsolationError. It waits for no other copy."""
    try:
        _common_dir(project)
        return _start(project, from_ref)
    except (GitError, OSError, ValueError) as error:
        raise IsolationError(f"The start of a job in {project.name} could not be read: {error}") from error


def start_commit(project: Project, from_ref: str | None) -> str:
    """Return the commit that a job would start from now, as find_start finds it."""
    try:
        _common_dir(project)
        return _base(project, from_ref)[1]
    except (GitError, OSError, ValueError) as error:
        raise IsolationError(f"The start of a job in {project.name} could not be read: {error}") from error


def is_own(main: Path, commit: str) -> bool:
    """Say whether a commit is the person's own, or raise IsolationError if that cannot be checked.

    It is if it is in a local branch that Retep did not make, or in the default branch of origin.
    Nothing else counts, because others can push branches and tags, and choose an author's name.
    """
    if COMMIT_ID.fullmatch(commit) is None:
        raise IsolationError("The start of the job is not a full commit ID.")
    # A pattern in --exclude also matches names with further slashes.
    args = ["rev-list", "--max-count=1", commit, "--not", "--exclude=retep/*", "--branches"]
    try:
        # Unlike rev-parse, this leaves out a ref that is missing or leads to nothing.
        asked = ["for-each-ref", "--format=%(refname) %(objectname) %(symref)", DEFAULT_BRANCH]
        for line in run_git(main, asked, as_stored=True).splitlines():
            name, tip, target = line.split(" ", 2)
            # A branch that somebody named HEAD, or HEAD/x, could be there instead. It is no link.
            if name == DEFAULT_BRANCH and target.startswith(REMOTE_BRANCHES):
                args.append(tip)
        return run_git(main, args, OWN_SECONDS, as_stored=True).strip() == ""
    except (GitError, OSError, ValueError) as error:
        raise IsolationError(f"Whose commit this starts from could not be checked: {error}") from error


def job_behind(folder: Path, commit: str) -> str | None:
    """Return the job that made this commit or one before it, if there is one.

    A commit counts only while it is on no branch or tag but those Retep made.
    """
    args = ["rev-list", "--max-count=1", "--no-commit-header", "--format=%s"]
    args.extend(["--grep=^Retep job [0-9a-f]*: ", commit, "--not"])
    args.extend(["--exclude=retep/*", "--branches", "--exclude=*/retep/*", "--remotes", "--tags"])
    try:
        title = run_git(folder, args, as_stored=True)
    except GitError as error:
        raise IsolationError(f"The copy could not be read: {error}") from error
    # Anybody can write a message with such a line in it.
    found = re.match(r"Retep job ([0-9a-f]+): ", title)
    if found is None:
        return None
    return found.group(1)


def commit(workspace: Workspace, message: str, made: dict[str, str] | None = None) -> str | None:
    """Commit everything in the workspace and return the commit, or None without changes.

    made is what untracked returned before the agent began. Such a file is left out for as long
    as it is as it was then.
    """
    ref = f"refs/heads/{workspace.branch}"
    try:
        # "git commit" could run git status inside a repository that the agent made here,
        # and with it programs named in that repository's configuration. These cannot.
        _stage(workspace, made)
        parent = _write(workspace, ["rev-parse", "--verify", ref]).strip()
        old_tree = _write(workspace, ["rev-parse", "--verify", f"{parent}^{{tree}}"]).strip()
        tree = _write(workspace, ["write-tree"]).strip()
        if tree == old_tree:
            return None
        created = _write(workspace, ["commit-tree", tree, "-p", parent, "-m", message]).strip()
        _write(workspace, ["update-ref", "-m", "commit by Retep", ref, created, parent])
    except (GitError, OSError) as error:
        raise IsolationError(f"The changes could not be committed: {error}") from error
    return created


def tip(workspace: Workspace) -> str:
    """Return the last commit on the workspace's branch, or raise IsolationError."""
    try:
        return _commit_id(workspace, f"refs/heads/{workspace.branch}")
    except GitError as error:
        raise IsolationError(f"The branch of the copy could not be read: {error}") from error


def merge(workspace: Workspace, commit: str, message: str) -> list[str]:
    """Merge a commit into the workspace's branch, or raise IsolationError.

    Returns the names of at most 50 files that clash, and then nothing has changed. An empty
    list means that the commit is in the branch now, or was before. What the commit holds is
    not trusted, so no program runs, and no file is lost that is not committed.
    """
    try:
        old = _ready_to_move(workspace, commit)
        if _is_in(workspace, commit, old):
            return []
        tree, found = merge_trees(workspace.git_dir, workspace.path, old, commit)
        clashing = []
        for name in found:
            # Where one side has a folder, git names the other side's file after its commit.
            for side in (old, commit):
                name = name.removesuffix(f"~{side}")
            if name not in clashing:
                clashing.append(name)
        before = _files_in(workspace, old)
        after = _files_in(workspace, tree)
        if not clashing:
            clashing = _same_on_disk(before, after)
        if clashing:
            return _storable(clashing[:MOST_CLASHES])
        _check_unchanged(workspace, old, before)
        args = ["commit-tree", tree, "-p", old, "-p", commit, "-m", message]
        created = _write(workspace, args).strip()
        _check_free(workspace, before, after, created)
        _move(workspace, old, created, keep_old=False)
    except (GitError, OSError, ValueError) as error:
        raise IsolationError(f"The work could not be combined: {_plain(str(error))}") from error
    return []


def bring_to(workspace: Workspace, commit: str) -> None:
    """Put the workspace's branch and files at a commit, or raise IsolationError.

    Files that git does not track stay. An old tip that is not in the commit is kept as
    refs/retep/kept/<name>/<number>, so that its work is not lost.
    """
    try:
        old = _ready_to_move(workspace, commit)
        before = _files_in(workspace, old)
        _check_unchanged(workspace, old, before)
        if old == commit:
            return
        after = _files_in(workspace, commit)
        same = _same_on_disk(before, after)
        if same:
            raise IsolationError(f"The commit has names that are the same file on a Mac: {_named(same)}.")
        _check_free(workspace, before, after, commit)
        _move(workspace, old, commit, keep_old=not _is_in(workspace, old, commit))
    except (GitError, OSError) as error:
        raise IsolationError(f"The copy could not be brought to the commit: {_plain(str(error))}") from error


def heal(workspace: Workspace) -> None:
    """Undo a merge or bring_to that was cut off, or raise IsolationError. Mostly there is none.

    To be called before an agent or a person gets the copy. A file that the move touches, and that
    somebody deleted, emptied or cut short after the cut-off, looks as the move itself can leave
    it, so it is put back. Its content is in a commit all the while.
    """
    if not (workspace.git_dir / MOVE_NOTE).exists():
        return
    try:
        _clear_locks(workspace)
        _check_branch(workspace)
        _heal(workspace)
    except (GitError, OSError) as error:
        raise IsolationError(f"The copy could not be put in order: {_plain(str(error))}") from error


def check_at_base(workspace: Workspace) -> None:
    """Raise IsolationError unless the branch and all tracked files are at the base commit.

    What git does not track does not count, nor does a file that a sparse checkout leaves out.
    """
    base = workspace.base_commit
    try:
        found = _ready_to_move(workspace, base)
        if found != base:
            raise IsolationError(f"The copy is at commit {found[:7]}, not at {base[:7]}.")
        # A file with this flag is taken for absent, so nothing else would notice what is in it.
        hidden = []
        for entry in _split(_write(workspace, ["ls-files", "-v", "-z"])):
            if entry.startswith("S ") and _on_disk(workspace, entry[2:]) is not None:
                hidden.append(entry[2:])
        if hidden:
            raise IsolationError(f"Git was told to overlook {_named(hidden)}, but there is something.")
        _check_unchanged(workspace, base, _files_in(workspace, base))
    except (GitError, OSError) as error:
        raise IsolationError(f"The copy could not be compared with its commit: {error}") from error


def bring_after_setup(workspace: Workspace, commit: str, aside: Path) -> None:
    """As bring_to, for a copy in which nothing but setup has worked.

    Setup often rewrites a tracked file, such as a lock file, or makes one that the commit has
    too. That is nobody's work, but bring_to would refuse to replace it. So such files are first
    moved to a new folder inside aside. Everything else that setup made stays where it is.
    """
    try:
        _back_to_branch(workspace, commit)
        old = _ready_to_move(workspace, commit)
        # Before, because git replaces no entry of the index that it was told to overlook.
        _overlook_nothing(workspace)
        # Only the index at first: a file that setup staged stays, and is just no longer tracked.
        _write(workspace, ["read-tree", "--reset", old])
        before = _files_in(workspace, old)
        _overlook_nothing(workspace)
        # Sorted, a folder that is now a link comes before the files that are found through it.
        _move_aside(workspace, sorted(_changed(workspace, before)), aside)
        # In a sparse checkout, this leaves out again what belongs to none of its folders.
        _write(workspace, ["read-tree", "--reset", "-u", old])
        _move_aside(workspace, _blocking(workspace, before, _files_in(workspace, commit)), aside)
    except (GitError, OSError) as error:
        raise IsolationError(f"What setup changed could not be moved away: {error}") from error
    bring_to(workspace, commit)


def bring_on(workspace: Workspace, commit: str, made: dict[str, str], aside: Path) -> None:
    """As bring_to, for a copy in which an agent has worked after setup.

    Files of made, as for commit, that the commit has too are first moved to a new folder inside
    aside. If anything else is in the way, nothing is moved, and bring_to refuses.
    """
    try:
        old = _ready_to_move(workspace, commit)
        before = _files_in(workspace, old)
        blocking = _blocking(workspace, before, _different(before, _files_in(workspace, commit)))
        if set(blocking) <= set(_still_as_made(workspace, before, made)):
            _move_aside(workspace, blocking, aside)
    except (GitError, OSError) as error:
        raise IsolationError(f"What setup made could not be moved away: {error}") from error
    bring_to(workspace, commit)


def bring_back(workspace: Workspace, commit: str, made: dict[str, str], aside: Path) -> None:
    """As bring_to, for a copy in which an agent has worked whose changes are dropped.

    Whatever it left is moved to a new folder inside aside, but for ignored files and those of made,
    as for commit, that are as they were. Its commits are kept, also if it left the branch.
    """
    try:
        _back_to_branch(workspace, commit, is_dropped=True)
        old = _ready_to_move(workspace, commit)
        # Before, because git replaces no entry of the index that it was told to overlook.
        _overlook_nothing(workspace)
        _write(workspace, ["read-tree", "--reset", old])
        before = _files_in(workspace, old)
        _overlook_nothing(workspace)
        left = [*_changed(workspace, before), *_left_untracked(workspace, before, made)]
        _move_aside(workspace, sorted(left), aside, "agent")
        _write(workspace, ["read-tree", "--reset", "-u", old])
        _move_aside(workspace, _blocking(workspace, before, _files_in(workspace, commit)), aside, "agent")
        bring_to(workspace, commit)
        # Its own .gitignore may have hidden files until now, and what it committed as a
        # repository inside the copy is still there.
        _move_aside(workspace, _left_untracked(workspace, _files_in(workspace, commit), made), aside, "agent")
    except (GitError, OSError) as error:
        raise IsolationError(f"What an agent left could not be moved away: {error}") from error


def _left_untracked(workspace: Workspace, tracked: dict[str, str], made: dict[str, str]) -> list[str]:
    """Return what is neither tracked nor ignored, but for the files of made that are as they were."""
    as_made = set(_still_as_made(workspace, tracked, made))
    names = []
    for name in _split(_write(workspace, ["ls-files", "--others", "--exclude-standard", "-z"])):
        if name not in as_made:
            names.append(name.rstrip("/"))  # Only a repository is listed as a folder.
    return names


def untracked(workspace: Workspace) -> dict[str, str]:
    """Return what identifies the content of each file that git neither tracks nor ignores, by name."""
    found = {}
    try:
        for name in _split(_write(workspace, ["ls-files", "--others", "--exclude-standard", "-z"])):
            identity = _identity(workspace, name)
            if identity is not None:
                found[name] = identity
    except (GitError, OSError) as error:
        raise IsolationError(f"What setup made could not be listed: {error}") from error
    return found


def left_as_made(workspace: Workspace, made: dict[str, str]) -> tuple[list[str], str]:
    """Return the files of made, as for commit, that it leaves out, and how to name them to a person."""
    try:
        names = _still_as_made(workspace, _files_in(workspace, tip(workspace)), made)
    except (GitError, OSError) as error:
        raise IsolationError(f"What setup made could not be compared: {error}") from error
    return names, _named(names)


def is_sparse(workspace: Workspace) -> bool:
    """Say whether a file of the copy is missing on purpose, as in a sparse checkout."""
    try:
        for entry in _split(_write(workspace, ["ls-files", "-v", "-z"])):
            if entry[0] in "sS" and _on_disk(workspace, entry[2:]) is None:
                return True
    except (GitError, OSError) as error:
        raise IsolationError(f"The files of the copy could not be listed: {error}") from error
    return False


def write_diff(workspace: Workspace, target: Path, made: dict[str, str] | None = None) -> list[str]:
    """Write the changes since the base commit to target and return the changed file names.

    made is as for commit.
    """
    compare = ["diff-index", "--cached", "--no-ext-diff", "--no-textconv"]
    try:
        _stage(workspace, made)
        patch = ["--binary", "--find-renames", f"--output={target.absolute()}"]
        _write(workspace, compare + patch + [workspace.base_commit])
        listing = _write(
            workspace, compare + ["--no-renames", "--name-only", "-z", workspace.base_commit]
        )
    except (GitError, OSError) as error:
        raise IsolationError(f"The changes could not be compared: {error}") from error
    return _storable(_split(listing))


def _common_dir(project: Project) -> Path:
    """Return the project's git data, refusing any repository that is not its own."""
    refusal = f"{project.name} has no git repository of its own."
    if project.kind != "git" or not (project.path / ".git").exists():
        raise IsolationError(refusal)
    top = paths.true_path(Path(_line(project.path, ["rev-parse", "--show-toplevel"])))
    if top != paths.true_path(project.path):
        raise IsolationError(refusal)
    common_dir = _read_common_dir(project.path)
    home = Path.home()
    if top == paths.true_path(home):
        raise IsolationError("The home folder's repository is never used for jobs.")
    if (home / ".git").exists() and common_dir == _read_common_dir(home):
        raise IsolationError("The home folder's repository is never used for jobs.")
    return common_dir


def _read_common_dir(path: Path) -> Path:
    # The answer is relative to path, unless it is absolute.
    return paths.true_path(path / _line(path, ["rev-parse", "--git-common-dir"]))


def _base(project: Project, from_ref: str | None) -> tuple[str, str]:
    """Return the name and the commit that the copy starts from."""
    if from_ref is None:
        try:
            commit_id = _line(project.path, ["rev-parse", "--verify", "HEAD^{commit}"])
        except GitError as error:
            kind = NoCommit if _is_unborn(project.path) else IsolationError
            raise kind(f"{project.name} has no commit to start from.") from error
        # The branch, or "HEAD" when none is checked out.
        return _line(project.path, ["rev-parse", "--abbrev-ref", "HEAD"]), commit_id
    shown = redact(" ".join(from_ref.split()))
    if from_ref.startswith("-"):
        raise IsolationError(f'"{shown}" is not a branch or commit.')
    try:
        commit_id = _line(project.path, ["rev-parse", "--verify", f"{from_ref}^{{commit}}"])
    except GitError as error:
        raise IsolationError(f'{project.name} has no branch or commit "{shown}".') from error
    return from_ref, commit_id


def _is_unborn(path: Path) -> bool:
    """Say whether the branch that is checked out has no commit yet. If git cannot say, it has."""
    try:
        branch = _line(path, ["symbolic-ref", "HEAD"])
        return _line(path, ["for-each-ref", "--format=%(refname)", branch]) == ""
    except GitError:
        return False


def _start(project: Project, from_ref: str | None) -> Start:
    base_ref, base_commit = _base(project, from_ref)
    return Start(base_ref, base_commit, _count_uncommitted(project.path))


def _check_is_there(project: Project, commit: str) -> None:
    """Raise IsolationError if git has deleted a commit that a job was to start from."""
    try:
        _line(project.path, ["rev-parse", "--verify", f"{commit}^{{commit}}"])
    except GitError as error:
        raise IsolationError(
            f"Commit {commit[:7]}, where this job was to start, is no longer in {project.name}."
        ) from error


def _count_uncommitted(path: Path) -> int:
    """Count changed and new files. Repositories and worktrees inside path do not count."""
    args = ["status", "--porcelain", "-z", "--untracked-files=all"]
    # Looking inside a submodule would run the filters its own configuration names.
    args.extend(["--ignore-submodules=dirty", "--find-renames=100%"])
    count = 0
    entries = iter(run_git(path, args, STATUS_SECONDS).split("\0"))
    for entry in entries:
        if not entry or (entry.startswith("?? ") and entry.endswith("/")):
            continue
        count += 1
        if "R" in entry[:2] or "C" in entry[:2]:
            # The old path follows as a separate entry.
            next(entries, None)
    return count


def _settle(git_dir: Path, path: Path) -> None:
    """Make sure that files which a filter wrote do not look changed to a commit without it.

    Git compares the contents of files written in the same second as its index. Once the
    index is newer than they are, it trusts their recorded size and time.
    """
    if run_git_write(git_dir, path, ["ls-files", "--modified", "-z"]):
        time.sleep(1.1)
        os.utime(git_dir / "index")


def _in_the_way(path: Path) -> IsolationError:
    return IsolationError(
        f"There is already something at {path} that Retep did not put there. It was left alone."
        " Move it away, then try again."
    )


def _put_leftovers_away(common_dir: Path, main: Path, path: Path, branch: str, tip: str) -> None:
    """Make room for a copy after a create that failed or was cut off, without deleting anything.

    Only worktrees of the job's own branch are moved. Whatever else is at path, or beside the
    copies being made, is somebody else's and stays.
    """
    left = [path]
    places = Path(paths.worktree_places(path.name))
    for place in sorted(places.parent.iterdir()):
        if place.name.startswith(places.name):
            left.append(place)
    was_moved = False
    for place in left:
        try:
            with _opened(place) as folder:
                git_dir = _own_git_dir(common_dir, folder, main, branch)
                target = None if git_dir is None else _to_set_aside(place, folder, main)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as error:
            if error.errno == errno.ELOOP:
                continue  # A link, which is never one of the job's.
            raise
        if target is not None:
            _note_place(git_dir, target)
            was_moved = True
    if not run_git(main, ["for-each-ref", f"refs/heads/{branch}"]):
        return
    if was_moved or _has_worktree(common_dir, main, f"refs/heads/{branch}"):
        # A worktree on it goes along with the new name, wherever it is.
        retire_branch(common_dir, main, branch)
    else:
        # Nothing is on the branch but the commit it started from, or this is refused.
        # If a setup made it a link to another branch, that one stays.
        run_git_write(common_dir, main, ["update-ref", "--no-deref", "-d", f"refs/heads/{branch}", tip])


def _own_git_dir(common_dir: Path, folder: int, main: Path, branch: str) -> Path | None:
    """Return the git data of an opened folder if it is this repository's worktree on this branch."""
    kind, _, data = (_plain_text(".git", folder) or "").rstrip("\n").partition(": ")
    git_dir = Path(data)
    if kind != "gitdir" or git_dir.parent != common_dir / "worktrees" or not git_dir.is_dir():
        return None
    try:
        # From the project's folder, because the path of this one may lead elsewhere by now.
        head = run_git_write(git_dir, main, ["symbolic-ref", "HEAD"]).strip()
    except GitError:
        return None
    return git_dir if head == f"refs/heads/{branch}" else None


def _split(listing: str) -> list[str]:
    """Return the entries of a listing that git ended with NUL characters."""
    entries = []
    for entry in listing.split("\0"):
        if entry:
            entries.append(entry)
    return entries


def _storable(names: list[str]) -> list[str]:
    """Return names that the database accepts, which refuses text that is not valid UTF-8."""
    stored = []
    for name in names:
        stored.append(name.encode("utf-8", "surrogateescape").decode("utf-8", "replace"))
    return stored


def _named(names: list[str]) -> str:
    """Return the first few names for an error. An agent chose them, so only plain text is kept."""
    shown = []
    for name in _storable(names[:MOST_NAMED]):
        shown.append(_plain(redact(name)))
    text = ", ".join(shown)
    if len(names) > MOST_NAMED:
        text += f" and {len(names) - MOST_NAMED} more"
    return text


def _plain(text: str) -> str:
    """Return the start of a text that holds what an agent chose, without control characters."""
    characters = []
    for character in text[:MOST_SHOWN]:
        characters.append(character if character.isprintable() else " ")
    if len(text) > MOST_SHOWN:
        characters.append("…")
    return "".join(characters)


def _commit_id(workspace: Workspace, name: str) -> str:
    return _write(workspace, ["rev-parse", "--verify", f"{name}^{{commit}}"]).strip()


def _is_in(workspace: Workspace, commit: str, other: str) -> bool:
    """Say whether a commit is another one, or came before it."""
    return _write(workspace, ["rev-list", "--max-count=1", commit, "--not", other]) == ""


def _ready_to_move(workspace: Workspace, commit: str) -> str:
    """Return the tip of the workspace's branch, once a move that was cut off is finished."""
    if COMMIT_ID.fullmatch(commit) is None or _commit_id(workspace, commit) != commit:
        raise IsolationError("What to combine is not a full commit ID.")
    _clear_locks(workspace)
    _check_branch(workspace)
    _heal(workspace)
    return tip(workspace)


def _back_to_branch(workspace: Workspace, commit: str, is_dropped: bool = False) -> None:
    """Let HEAD of a copy be its own branch again after something else was checked out.

    Commits on no branch are kept. If setup had moved the copy's own branch before, this raises
    IsolationError, but not with is_dropped, when nothing on that branch is needed any more.
    """
    ref = f"refs/heads/{workspace.branch}"
    _clear_locks(workspace)
    try:
        head = _write(workspace, ["rev-parse", "--symbolic-full-name", "HEAD"]).strip()
    except GitError:
        head = ""  # A branch without a commit.
    if head == ref:
        return
    at = tip(workspace)
    if not is_dropped and at not in (workspace.base_commit, commit):
        raise IsolationError(f"Its branch was left. Run there: git switch {workspace.branch}")
    if head == "HEAD":
        detached = _commit_id(workspace, "HEAD")
        if not _is_in(workspace, detached, at):
            _keep(workspace, detached)
    _write(workspace, ["symbolic-ref", "-m", "back by Retep", "HEAD", ref])


def _overlook_nothing(workspace: Workspace) -> None:
    """Take back what git was told to overlook, and keep what the index knows of the files.

    A new index would not know which files a filter wrote, and they would all look changed.
    """
    assumed = []
    skipped = []
    for entry in _split(_write(workspace, ["ls-files", "-v", "-z"])):
        if entry[0].islower():
            assumed.append(f"{entry[2:]}\0")
        if entry[0] in "sS":
            skipped.append(f"{entry[2:]}\0")
    # Git does only one of the two at a time.
    for option, names in (("--no-assume-unchanged", assumed), ("--no-skip-worktree", skipped)):
        if names:
            _write(workspace, ["update-index", option, "-z", "--stdin"], given="".join(names))


def _identity(workspace: Workspace, name: str) -> str | None:
    """Return what tells a file or link from one with another content, or None if it is neither."""
    found = _on_disk(workspace, name)
    if found is None:
        return None
    path = workspace.path / name
    if stat.S_ISLNK(found.st_mode):
        return "link " + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
    if not stat.S_ISREG(found.st_mode):
        return None
    kind = "program" if found.st_mode & stat.S_IXUSR else "file"
    with open(path, "rb") as file:
        return f"{kind} {hashlib.file_digest(file, 'sha256').hexdigest()}"


def _still_as_made(workspace: Workspace, tracked: dict[str, str], made: dict[str, str]) -> list[str]:
    """Return which files of made are still as they were, and not among the tracked ones."""
    names = []
    for name, identity in made.items():
        if name not in tracked and _identity(workspace, name) == identity:
            names.append(name)
    return names


def _files_in(workspace: Workspace, tree: str) -> dict[str, str]:
    """Return the mode, type and object of every file in a tree or commit, by name."""
    files = {}
    for entry in _split(_write(workspace, ["ls-tree", "-r", "-z", "--full-tree", tree])):
        # "<mode> <type> <object>\t<path>"
        details, _, name = entry.partition("\t")
        files[name] = details
    return files


def _changed(workspace: Workspace, files: dict[str, str], index: Path | None = None) -> list[str]:
    """Return which of the files in an index are not on disk as they are there.

    files is what the index holds. Repositories inside the copy do not count, as in _stage.
    """
    changed = []
    overlooked = []
    args = ["ls-files", "-v", "--cached", "--modified", "-z"]
    for entry in _split(_write(workspace, args, index)):
        tag, name = entry[0], entry[2:]
        if tag.islower():
            overlooked.append(name)
        elif tag == "C":
            is_pointer = files.get(name, "").startswith(GITLINK_MODE)
            if not is_pointer or not (workspace.path / name / ".git").exists():
                changed.append(name)
    if overlooked:
        # Git would not say whether they changed, and would replace them all the same.
        raise IsolationError(
            f"Git was told to overlook changes to {_named(overlooked)}, so they could be lost."
            " In the copy, run: git update-index --no-assume-unchanged <file>"
        )
    folders = set()
    for name in files:
        folders.update(_folders_of(name))
    for folder in sorted(folders):
        # Git looks through a link in the place of a folder, and may find the same files there.
        if (workspace.path / folder).is_symlink():
            changed.append(folder)
    return changed


def _tree_of(workspace: Workspace, commit: str) -> str:
    return _write(workspace, ["rev-parse", "--verify", f"{commit}^{{tree}}"])


def _check_unchanged(workspace: Workspace, commit: str, files: dict[str, str]) -> None:
    """Raise IsolationError if a tracked file is not as in the commit, which holds these files."""
    changed = _changed(workspace, files)
    if changed:
        raise IsolationError(f"The copy has changes that are not committed: {_named(changed)}.")
    if _tree_of(workspace, commit) != _write(workspace, ["write-tree"]):
        raise IsolationError("The copy has staged changes that are not committed.")


def _check_free(
    workspace: Workspace, before: dict[str, str], after: dict[str, str], commit: str
) -> None:
    """Raise IsolationError if the files of a commit cannot take the place of those before."""
    # Those that go count as well, because healing may have to write them again.
    long = _too_long(workspace, [*_different(before, after), *_different(after, before)])
    if long:
        raise IsolationError(f"A path is too long for this Mac: {_named(long)}.")
    # Git refuses names such as .git. Later on, that would be harder to tell from a trouble.
    _write(workspace, ["read-tree", "--dry-run", "--reset", "-u", commit])
    blocking = _blocking(workspace, before, _different(before, after))
    if blocking:
        raise IsolationError(
            f"Files that are not committed are in the way: {_named(blocking)}."
            " Move them out of the copy, then try again."
        )


def _different(before: dict[str, str], after: dict[str, str]) -> dict[str, str]:
    """Return the files of after that before does not have, or has with another content."""
    different = {}
    for name, details in after.items():
        if before.get(name) != details:
            different[name] = details
    return different


def _folded(name: str) -> str:
    """Return the same text for all names that a Mac takes for the same file."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def _folders_of(name: str) -> list[str]:
    """Return the folders that a file is in, the outermost first."""
    folders = []
    end = name.find("/")
    while end != -1:
        folders.append(name[:end])
        end = name.find("/", end + 1)
    return folders


def _same_on_disk(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Return the files of after that a Mac cannot keep apart, if before did not have them all.

    Capitals do not count there, nor how an accent is written. One of the files would replace
    the other, or files would go through a link that has the name of their folder.
    """
    if after.keys() <= before.keys():
        return []
    spellings = {}
    folders = set()
    new_folders = set()
    folded_folders = {}
    for name in after:
        spellings.setdefault(_folded(name), []).append(name)
        for folder in _folders_of(name):
            if folder not in folded_folders:
                folded_folders[folder] = _folded(folder)
            folders.add(folded_folders[folder])
            if name not in before:
                new_folders.add(folded_folders[folder])
    same = []
    for folded, names in spellings.items():
        is_new = False
        for name in names:
            if name not in before:
                is_new = True
        if (is_new and (len(names) > 1 or folded in folders)) or folded in new_folders:
            same.extend(names)
    return same


def _too_long(workspace: Workspace, names: list[str]) -> list[str]:
    """Return the names that a full path cannot hold, in the copy or where healing compares.

    Git writes some of them all the same, because it names files relative to the copy.
    """
    # tempfile adds eight characters.
    comparing = workspace.git_dir / f"{COMPARING}12345678"
    room = LONGEST_PATH - 1 - max(len(os.fsencode(workspace.path)), len(os.fsencode(comparing)))
    long = []
    for name in names:
        longest = 0
        for part in name.split("/"):
            longest = max(longest, len(part.encode("utf-16-le", "surrogatepass")) // 2)
        if longest > LONGEST_NAME or len(os.fsencode(name)) > room:
            long.append(name)
    return long


def _by_spelling(files: dict[str, str]) -> dict[str, str]:
    """Return the names of files by what they are folded to."""
    spellings = {}
    for name in files:
        spellings[_folded(name)] = name
    return spellings


def _is_one_of(workspace: Workspace, name: str, files: dict[str, str], spellings: dict[str, str]) -> bool:
    """Say whether what is on disk at a name is one of the files, maybe in another spelling."""
    if name in files:
        return True
    other = spellings.get(_folded(name))
    if other is None:
        return False
    there = _on_disk(workspace, name)
    found = _on_disk(workspace, other)
    return there is not None and found is not None and os.path.samestat(there, found)


def _blocking(workspace: Workspace, known: dict[str, str], wanted: dict[str, str]) -> list[str]:
    """Return what is on disk, but not known, and would be lost if the wanted files were written.

    Git replaces such files without a word, whether they are ignored or not.
    """
    spellings = _by_spelling(known)
    blocking = []
    is_open = {}  # by folder: whether there is such a folder, so that files in it can be, too
    for name, details in wanted.items():
        goes_on = True
        for folder in _folders_of(name):
            if folder not in is_open:
                found = _on_disk(workspace, folder)
                is_open[folder] = found is not None and stat.S_ISDIR(found.st_mode)
                is_file = found is not None and not is_open[folder]
                if is_file and not _is_one_of(workspace, folder, known, spellings):
                    blocking.append(folder)
            if not is_open[folder]:
                goes_on = False
                break
        found = _on_disk(workspace, name) if goes_on else None
        if found is None:
            continue
        if not stat.S_ISDIR(found.st_mode):
            if not _is_one_of(workspace, name, known, spellings):
                blocking.append(name)
        elif not details.startswith(GITLINK_MODE):
            # A submodule leaves its folder as it is. A file takes the place of all that is in it.
            for inside in _files_below(workspace.path, name):
                if not _is_one_of(workspace, inside, known, spellings):
                    blocking.append(inside)
    return blocking


def _move_aside(workspace: Workspace, names: list[str], aside: Path, by: str = "setup") -> None:
    """Move what is at these names in the workspace to a new folder inside aside, if anything is."""
    folder = None
    for name in names:
        if _on_disk(workspace, name) is None:
            continue
        if folder is None:
            folder = Path(tempfile.mkdtemp(prefix=f"changed-by-{by}.", dir=aside))
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        renames.move_new(workspace.path / name, target)


def _on_disk(workspace: Workspace, name: str) -> os.stat_result | None:
    """Return what is at a name in the workspace, or None. No link is followed, on the way neither."""
    try:
        for folder in _folders_of(name):
            if not stat.S_ISDIR(os.lstat(workspace.path / folder).st_mode):
                return None
        return os.lstat(workspace.path / name)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as error:
        if error.errno == errno.EILSEQ:
            return None  # Nothing can have such a name. One too long for a path can be there.
        raise


def _is_file(workspace: Workspace, name: str) -> bool:
    """Say whether there is a file or a link at a name, and not a folder or nothing."""
    found = _on_disk(workspace, name)
    return found is not None and not stat.S_ISDIR(found.st_mode)


def _files_below(top: Path, folder: str) -> list[str]:
    """Return every file and link below a folder, relative to top."""

    def fail(error: OSError) -> None:
        raise error

    names = []
    for place, folders, files in os.walk(top / folder, onerror=fail):
        for name in folders:
            if os.path.islink(os.path.join(place, name)):
                files.append(name)
        for name in files:
            names.append(os.path.relpath(os.path.join(place, name), top))
    return names


def _move(workspace: Workspace, old: str, new: str, keep_old: bool) -> None:
    """Bring the workspace's files and then its branch from old to new, or leave both at old.

    The files come first, so the branch never is at a commit that cannot be written, and what
    was cut off only ever has to go back. The note is there from before the first change until
    after the last.
    """
    before = _files_in(workspace, old)
    after = _files_in(workspace, new)
    _note_move(workspace, old, new)
    try:
        if keep_old:
            _keep(workspace, old)
        try:
            _write(workspace, ["read-tree", "--reset", "-u", new])
        except GitError as error:
            # Of content that a partial clone lacks, git tells only the ID.
            for name, details in after.items():
                if details.split(" ")[2] in str(error):
                    raise IsolationError(f"The content of {_named([name])} is not in this repository.") from error
            raise
        wrong = _not_written(workspace, before, after)
        if wrong:
            raise IsolationError(f"These files could not be written or removed: {_named(wrong)}.")
        ref = f"refs/heads/{workspace.branch}"
        _write(workspace, ["update-ref", "--no-deref", "-m", "moved by Retep", ref, new, old])
    except (GitError, OSError, IsolationError):
        # A git that failed may still have moved the branch, as its last step.
        if tip(workspace) != new:
            _go_back(workspace, old, new)
            (workspace.git_dir / MOVE_NOTE).unlink()
            raise
    try:
        (workspace.git_dir / MOVE_NOTE).unlink()
    except OSError:
        pass  # All is done, and the next move or commit sees that.


def _note_move(workspace: Workspace, old: str, new: str) -> None:
    """Write down a move, so that it is there whole or not at all, also after a power cut."""
    draft = workspace.git_dir / f"{MOVE_NOTE}.new"
    with open(draft, "w", encoding="utf-8") as file:
        file.write(f"{old} {new}\n")
        file.flush()
        os.fsync(file.fileno())
    os.replace(draft, workspace.git_dir / MOVE_NOTE)


def _keep(workspace: Workspace, commit: str) -> None:
    """Keep a commit under the first free number, unless it is kept already."""
    place = f"{KEPT_REFS}{workspace.branch.removeprefix('retep/')}/"
    _clear_locks(workspace, list((workspace.common_dir / place).glob("*.lock")))
    must_be_new = "0" * len(commit)
    while True:
        kept = {}
        for line in _write(workspace, ["for-each-ref", "--format=%(refname) %(objectname)", place]).splitlines():
            name, _, target = line.partition(" ")
            kept[name] = target
        if commit in kept.values():
            return
        number = 1
        while f"{place}{number}" in kept:
            number += 1
        name = f"{place}{number}"
        try:
            _write(workspace, ["update-ref", "--no-deref", name, commit, must_be_new])
            return
        except GitError:
            # Somebody else may have taken the number just now. The next one is free.
            if not _write(workspace, ["for-each-ref", name]):
                raise


def _heal(workspace: Workspace) -> None:
    """Undo a move of files that was cut off, or raise IsolationError if something else changed.

    Otherwise a commit would record files that are partly from before the move and partly after.
    """
    # Files are written there, so it must not lead elsewhere.
    if workspace.path.is_symlink():
        raise IsolationError(f"{workspace.path} is a link, so it is not used.")
    note = workspace.git_dir / MOVE_NOTE
    try:
        text = note.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return
    old, _, new = text.strip().partition(" ")
    if COMMIT_ID.fullmatch(old) is None or COMMIT_ID.fullmatch(new) is None:
        raise IsolationError(f"The note of a move that was cut off cannot be read: {note}")
    # One that outlived Retep would go on writing.
    end = time.monotonic() + GIT_SECONDS
    while (running := running_git(workspace.git_dir)) is not None:
        if time.monotonic() >= end:
            raise _still_working(running)
        time.sleep(0.2)
    now = tip(workspace)
    if now == old:
        _go_back(workspace, old, new)
    elif not _was_finished(workspace, old, new, now):
        raise IsolationError(
            "Combining work was cut off in this copy, and its branch was moved since. Nothing was changed."
            f" Look whether its files are as they should be, then delete {note}"
        )
    note.unlink()


def _was_finished(workspace: Workspace, old: str, new: str, now: str) -> bool:
    """Say whether the branch, which is at now, was at new. It comes there as the last step."""
    if not _is_in(workspace, new, now):
        return False
    # On the way back to an earlier commit, new is in all that comes after old as well.
    return not _is_in(workspace, new, old) or not _is_in(workspace, old, now)


def _go_back(workspace: Workspace, old: str, new: str) -> None:
    """Put the files back to old after a move to new that did not end, or raise IsolationError.

    Only what the move itself can have left is replaced: a file as in old or in new, or the
    beginning of one. With anything else, everything stays as it is.
    """
    trouble = "Combining work was cut off in this copy, and since then"
    staged = _write(workspace, ["write-tree"])
    if staged not in (_tree_of(workspace, old), _tree_of(workspace, new)):
        raise IsolationError(f"{trouble} other changes were staged. Nothing was replaced.")
    before = _files_in(workspace, old)
    after = _files_in(workspace, new)
    moving = {**_different(before, after), **_different(after, before)}
    with _spare_index(workspace, old) as at_old, _spare_index(workspace, new) as at_new:
        untouched = []
        moved = []
        for name in _changed(workspace, before, at_old):
            if name not in moving:
                untouched.append(name)
            elif _is_file(workspace, name):
                moved.append(name)
        for name in moving:
            if name not in before and _is_file(workspace, name):
                moved.append(name)
        lost = _blocking(workspace, {**after, **before}, moving)
        lost.extend(_unlike(workspace, before, at_old, untouched, may_be_cut=False))
        unlike_old = _unlike(workspace, before, at_old, moved, may_be_cut=True)
        lost.extend(_unlike(workspace, after, at_new, unlike_old, may_be_cut=True))
        if lost:
            raise IsolationError(f"{trouble} files were changed: {_named(lost)}. Nothing was replaced.")
        # Git removes a file that the index has and old has not, and writes those that differ.
        spellings = _by_spelling(before)
        entries = []
        for name in moved:
            if not _is_one_of(workspace, name, before, spellings):
                mode, _, blob = after[name].split(" ")
                entries.append(f"{mode} {blob} 0\t{name}\0")
        _write(workspace, ["update-index", "-q", "--refresh"], at_old)
        add = ["update-index", "--add", "--replace", "-z", "--index-info"]
        _write(workspace, add, at_old, "".join(entries))
        _write(workspace, ["read-tree", "--reset", "-u", old], at_old)
        wrong = _not_written(workspace, after, before, at_old)
        if wrong:
            raise IsolationError(f"These files could not be put back: {_named(wrong)}.")
        # Only now, because the index has to be of old or of new if this is cut off as well.
        os.replace(at_old, workspace.git_dir / "index")


@contextmanager
def _spare_index(workspace: Workspace, commit: str) -> Iterator[Path]:
    """Make an index of a commit beside the workspace's own, for as long as it is needed."""
    spare = workspace.git_dir / f"retep-index.{secrets.token_hex(8)}"
    try:
        # What the index knows of the files saves reading them all.
        shutil.copyfile(workspace.git_dir / "index", spare)
        _write(workspace, ["read-tree", "--reset", commit], spare)
        yield spare
    finally:
        spare.unlink(missing_ok=True)


def _not_written(
    workspace: Workspace, before: dict[str, str], after: dict[str, str], index: Path | None = None
) -> list[str]:
    """Return the files that are not on disk as in after, whose index is given, or still are.

    Git does not fail if it cannot remove a file, or if one file replaces another whose name is
    the same to the system.
    """
    wrong = _unlike(workspace, after, index, _changed(workspace, after, index), may_be_cut=False)
    spellings = _by_spelling(after)
    for name, details in before.items():
        if name in after or details.startswith(GITLINK_MODE) or not _is_file(workspace, name):
            continue
        if not _is_one_of(workspace, name, after, spellings):
            wrong.append(name)
    return wrong


def _unlike(
    workspace: Workspace, files: dict[str, str], index: Path | None, names: list[str], may_be_cut: bool
) -> list[str]:
    """Return which names on disk are not as git writes the files, whose index is given.

    With may_be_cut, the beginning of such a file is enough. Git writes its files for this once
    more, because their line ends and other things depend on the project's settings.
    """
    if not names:
        return []
    folded = set()
    for name in names:
        folded.add(_folded(name))
    wanted = []
    for name in files:
        if _folded(name) in folded:
            wanted.append(f"{name}\0")
    unlike = []
    with tempfile.TemporaryDirectory(prefix=COMPARING, dir=workspace.git_dir) as place:
        args = ["checkout-index", "--force", f"--prefix={place}/", "-z", "--stdin"]
        _write(workspace, args, index, "".join(wanted))
        for name in names:
            if not _is_like(workspace.path / name, Path(place) / name, may_be_cut):
                unlike.append(name)
    return unlike


def _is_like(file: Path, written: Path, may_be_cut: bool) -> bool:
    if file.is_symlink() or written.is_symlink():
        return file.is_symlink() and written.is_symlink() and os.readlink(file) == os.readlink(written)
    if not file.is_file() or not written.is_file():
        return False
    if (file.stat().st_mode ^ written.stat().st_mode) & stat.S_IXUSR:
        return False
    content = file.read_bytes()
    whole = written.read_bytes()
    return content == whole or (may_be_cut and whole.startswith(content))


def _check_branch(workspace: Workspace) -> None:
    head = _write(workspace, ["rev-parse", "--symbolic-full-name", "HEAD"]).strip()
    if head != f"refs/heads/{workspace.branch}":
        raise IsolationError(f"The worktree is no longer on branch {workspace.branch}.")


def _stage(workspace: Workspace, made: dict[str, str] | None = None) -> None:
    """Put everything in the workspace into its index, except repositories inside it.

    made is as for commit.

    Git would record those only as a commit ID, fail on one without commits, and run git
    status inside one already recorded, which can start programs that the agent chose.
    """
    _clear_locks(workspace)
    _check_branch(workspace)
    _heal(workspace)
    args = ["add", "--all", "--", "."]
    for entry in _write(workspace, ["ls-files", "--stage", "-z"]).split("\0"):
        # "<mode> <object> <stage>\t<path>"
        details, _, name = entry.partition("\t")
        if details.startswith(GITLINK_MODE) and (workspace.path / name / ".git").exists():
            args.append(f":(exclude,literal){name}")
    others = ["ls-files", "--others", "--exclude-standard", "-z"]
    for name in _write(workspace, others).split("\0"):
        # Only a repository is listed as a folder.
        if name.endswith("/"):
            args.append(f":(exclude,literal){name.rstrip('/')}")
    _write(workspace, args)
    if made:
        left_out = []
        for name in _still_as_made(workspace, _files_in(workspace, tip(workspace)), made):
            left_out.append(f"{name}\0")
        # Not as exceptions above, which git compares with every file. There can be thousands.
        _write(workspace, ["update-index", "--force-remove", "-z", "--stdin"], given="".join(left_out))


def _clear_locks(workspace: Workspace, others: list[Path] | None = None) -> None:
    """Remove the locks of a git that was killed. Nobody else would, and every commit would fail.

    others are further locks in the repository, of refs that belong to this workspace alone.
    """
    shared = [workspace.common_dir / "refs" / "heads" / f"{workspace.branch}.lock"]
    if others is not None:
        shared.extend(others)
    locks = [workspace.git_dir / "index.lock", workspace.git_dir / "HEAD.lock", *shared]
    began = time.monotonic()
    first_seen = None  # when a git was, so all of this takes at most both times together
    for lock in locks:
        while lock.exists():
            now = time.monotonic()
            running = running_git(workspace.git_dir, workspace.path)
            if running is not None:
                if first_seen is None:
                    first_seen = now
                if now - first_seen >= GIT_SECONDS:
                    raise _still_working(running)
            # A git anywhere can hold a shared one.
            may_be_held = lock in shared and now - began < OLD_LOCK_SECONDS and _is_new(lock)
            if running is None and not may_be_held:
                break
            time.sleep(0.2)
        lock.unlink(missing_ok=True)


def _still_working(running: str) -> IsolationError:
    error = IsolationError(
        f"{running} is still working in this copy. Nothing was changed. Try again when it has ended."
    )
    error.passes = True
    return error


def _is_new(lock: Path) -> bool:
    try:
        return time.time() - lock.stat().st_mtime < OLD_LOCK_SECONDS
    except FileNotFoundError:
        return False


def _read(workspace: Workspace, args: list[str]) -> str:
    try:
        return run_git(workspace.path, args, as_stored=True)
    except GitError as error:
        raise IsolationError(f"The copy could not be read: {error}") from error


def _write(workspace: Workspace, args: list[str], index: Path | None = None, given: str = "") -> str:
    return run_git_write(
        workspace.git_dir, workspace.path, args, as_stored=True, given=given, index=index
    )


def _line(path: Path, args: list[str]) -> str:
    return run_git(path, args, as_stored=True).rstrip("\n")
