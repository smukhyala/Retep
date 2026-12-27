"""Gives each job its own copy of a project, and collects what changed in it."""

import errno
import os
import secrets
import shlex
import stat
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from retep import paths, renames
from retep.gitio import (
    CHECK_OUT,
    WRITE_SECONDS,
    GitError,
    end_worktree_add,
    is_running_in,
    run_git,
    run_git_write,
)
from retep.models import Project
from retep.redact import redact

STATUS_SECONDS = 60
GITLINK_MODE = "160000"
SMALL = 65536  # bytes, far more than a .git file has
# Git holds the lock of a branch only for a moment. An older one was left behind.
OLD_LOCK_SECONDS = 10
# By repository. While git adds a worktree it reads the data of the others, and fails on one
# that another git has only half made.
_adding: dict[Path, threading.Lock] = {}


class IsolationError(Exception):
    """A copy cannot be made or used. The message is one line, fit to show."""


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


def create(project: Project, job_id: str, from_ref: str | None) -> Workspace:
    """Add a worktree on branch retep/<job_id>, or raise IsolationError."""
    try:
        common_dir = _common_dir(project)
        base_ref, base_commit = _base(project, from_ref)
        uncommitted = _count_uncommitted(project.path)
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
            args.extend([str(making), base_commit])
            with _adding.setdefault(common_dir, threading.Lock()):
                run_git_write(common_dir, project.path, args)
            making.chmod(0o700)
            git_dir = Path(_line(making, ["rev-parse", "--absolute-git-dir"]))
            run_git_write(git_dir, making, [*CHECK_OUT, branch, "--"], filters=True)
            _settle(git_dir, making)
            try:
                renames.move_new(making, path)
            except FileExistsError as error:
                raise _in_the_way(path) from error
            _note_place(git_dir, path)
        except (GitError, OSError, IsolationError):
            _put_leftovers_away(common_dir, project.path, path, branch, base_commit)
            raise
    except (GitError, OSError, ValueError) as error:
        raise IsolationError(f"A copy of {project.name} could not be made: {error}") from error
    return Workspace(
        path=path,
        branch=branch,
        base_ref=base_ref,
        base_commit=base_commit,
        common_dir=common_dir,
        git_dir=git_dir,
        uncommitted=uncommitted,
    )


def discard_unused(project: Project, job_id: str) -> None:
    """Make room after a create that Retep did not live to record, so its copy can be made again.

    Nobody should have used that copy, but nothing proves it, so its folder is set aside.
    A branch with commits that are nowhere else is no such copy, and raises IsolationError.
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
        others = [f"--exclude={branch}", "--branches", "--tags", "--remotes", "HEAD"]
        if run_git(project.path, ["rev-list", "--max-count=1", tip, "--not", *others]):
            raise IsolationError(f"Branch {branch} already exists.")
        _put_leftovers_away(common_dir, project.path, path, branch, tip)
    except (GitError, OSError, ValueError) as error:
        raise IsolationError(f"An unfinished copy could not be removed: {error}") from error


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

    Retep deletes no worktree. Between looking into a folder and deleting it, a program could
    still write there, and no system call does both at once. Moving it is one step that loses
    nothing: what is written at that moment goes along. Git still knows the worktree, with
    all it notes about it, until the person deletes the folder.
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


def unreviewed_job(workspace: Workspace) -> str | None:
    """Return the job whose commit the copy starts from or after, if there is one.

    A commit counts only while it is on no branch or tag but those Retep made.
    """
    args = ["rev-list", "--max-count=1", "--no-commit-header", "--format=%s"]
    args.extend(["--grep=^Retep job [0-9a-f]*: ", workspace.base_commit, "--not"])
    args.extend(["--exclude=retep/*", "--branches", "--exclude=*/retep/*", "--remotes", "--tags"])
    title = _read(workspace, args)
    if not title:
        return None
    return title.split()[2].rstrip(":")


def commit(workspace: Workspace, message: str) -> str | None:
    """Commit everything in the workspace and return the commit, or None without changes."""
    ref = f"refs/heads/{workspace.branch}"
    try:
        # "git commit" could run git status inside a repository that the agent made here,
        # and with it programs named in that repository's configuration. These cannot.
        _stage(workspace)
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


def write_diff(workspace: Workspace, target: Path) -> list[str]:
    """Write the changes since the base commit to target and return the changed file names."""
    compare = ["diff-index", "--cached", "--no-ext-diff", "--no-textconv"]
    try:
        _stage(workspace)
        patch = ["--binary", "--find-renames", f"--output={target.absolute()}"]
        _write(workspace, compare + patch + [workspace.base_commit])
        listing = _write(
            workspace, compare + ["--no-renames", "--name-only", "-z", workspace.base_commit]
        )
    except (GitError, OSError) as error:
        raise IsolationError(f"The changes could not be compared: {error}") from error
    names = []
    for name in listing.split("\0"):
        if name:
            # The database refuses text that is not valid UTF-8.
            names.append(name.encode("utf-8", "surrogateescape").decode("utf-8", "replace"))
    return names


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
            raise IsolationError(f"{project.name} has no commit to start from.") from error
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
    in_use = f"\0branch refs/heads/{branch}\0" in run_git(main, ["worktree", "list", "--porcelain", "-z"])
    if was_moved or in_use:
        # A worktree on it goes along with the new name, wherever it is.
        retire_branch(common_dir, main, branch)
    else:
        # Nothing is on the branch but the commit it started from, or this is refused.
        run_git_write(common_dir, main, ["update-ref", "-d", f"refs/heads/{branch}", tip])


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


def _stage(workspace: Workspace) -> None:
    """Put everything in the workspace into its index, except repositories inside it.

    Git would record those only as a commit ID, fail on one without commits, and run git
    status inside one already recorded, which can start programs that the agent chose.
    """
    _clear_locks(workspace)
    head = _write(workspace, ["rev-parse", "--symbolic-full-name", "HEAD"]).strip()
    if head != f"refs/heads/{workspace.branch}":
        raise IsolationError(f"The worktree is no longer on branch {workspace.branch}.")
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


def _clear_locks(workspace: Workspace) -> None:
    """Remove the locks of a git that was killed. Nobody else would, and every commit would fail."""
    branch_lock = workspace.common_dir / "refs" / "heads" / f"{workspace.branch}.lock"
    locks = [workspace.git_dir / "index.lock", workspace.git_dir / "HEAD.lock", branch_lock]
    end = time.monotonic() + WRITE_SECONDS
    for lock in locks:
        while lock.exists() and _is_held(lock, workspace, lock == branch_lock):
            if time.monotonic() >= end:
                raise GitError("another git is still working in the worktree")
            time.sleep(0.2)
        lock.unlink(missing_ok=True)


def _is_held(lock: Path, workspace: Workspace, is_shared: bool) -> bool:
    """Say whether a lock may still be in use. A git anywhere can hold a shared one."""
    if is_shared:
        try:
            if time.time() - lock.stat().st_mtime < OLD_LOCK_SECONDS:
                return True
        except FileNotFoundError:
            return False
    return is_running_in(workspace.git_dir, workspace.path)


def _read(workspace: Workspace, args: list[str]) -> str:
    try:
        return run_git(workspace.path, args)
    except GitError as error:
        raise IsolationError(f"The copy could not be read: {error}") from error


def _write(workspace: Workspace, args: list[str]) -> str:
    return run_git_write(workspace.git_dir, workspace.path, args)


def _line(path: Path, args: list[str]) -> str:
    return run_git(path, args).rstrip("\n")
