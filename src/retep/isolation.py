"""Gives each job its own copy of a project, and collects what changed in it."""

import os
import shlex
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from retep import paths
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
        path = paths.worktree_folder(job_id).resolve()
        try:
            if path.is_dir() and not os.listdir(path):
                # Left over. Git would remove it if it failed, with any metadata it was given.
                os.rename(path, paths.new_set_aside_folder(job_id) / project.path.name)
            # Without the files at first. If that step fails, as it often does for a filter or a
            # full disk, git would remove all that is in the folder, whoever put it there.
            args = ["worktree", "add", "--quiet", "--no-track", "--no-checkout", "-b", branch]
            args.extend([str(path), base_commit])
            with _adding.setdefault(common_dir, threading.Lock()):
                run_git_write(common_dir, project.path, args)
            path.chmod(0o700)
            git_dir = Path(_line(path, ["rev-parse", "--absolute-git-dir"]))
            run_git_write(git_dir, path, CHECK_OUT, filters=True)
            _settle(git_dir, path)
        except (GitError, OSError):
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
        path = paths.worktree_folder(job_id).resolve()
        # It may have outlived Retep. It would make the branch, or write files, later on.
        end_worktree_add(path)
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
    # Only for the agent's own git, and only if it is still the file that git made.
    old = f"gitdir: {workspace.git_dir}"
    try:
        if not link.is_symlink() and link.is_file() and link.read_text().strip() == old:
            # Beside the copy, because the project may be on another disk.
            new = workspace.path.with_name(workspace.path.name + ".link")
            new.write_text(f"gitdir: {git_dir}\n", encoding="utf-8")
            os.replace(new, link)
    except (OSError, ValueError) as error:
        raise IsolationError(f"The worktree could not be connected again: {error}") from error
    return replace(workspace, common_dir=common_dir, git_dir=git_dir)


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
        return _move_away(workspace.common_dir, main, workspace.path, [])
    except (GitError, OSError) as error:
        raise IsolationError(f"it could not be moved: {error}") from error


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


def _move_away(common_dir: Path, main: Path, path: Path, options: list[str]) -> Path:
    """Let git move a worktree to a new folder, and return where it is then."""
    parent = paths.new_set_aside_folder(path.name).resolve()
    target = parent / main.name
    try:
        run_git_write(common_dir, main, ["worktree", "move", *options, str(path), str(target)])
    except GitError:
        if not target.exists():
            raise
        # The folder went, but git may still look for it in the old place.
        run_git_write(common_dir, main, ["worktree", "repair", str(target)])
    return target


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


def _put_leftovers_away(common_dir: Path, main: Path, path: Path, branch: str, tip: str) -> None:
    """Make room for a copy after a create that failed or was cut off, without deleting anything.

    What is left is moved. An empty folder stays where it is, with its metadata, until the next
    copy is made.
    """
    if path.exists() and os.listdir(path):
        # Twice, because git locks a worktree while making it.
        try:
            _move_away(common_dir, main, path, ["--force", "--force"])
        except GitError:
            # Git does not know it as a worktree.
            os.rename(path, paths.new_set_aside_folder(path.name) / main.name)
        if run_git(main, ["for-each-ref", f"refs/heads/{branch}"]):
            retire_branch(common_dir, main, branch)
        return
    # Nothing is on the branch but the commit it started from, or this is refused.
    if run_git(main, ["for-each-ref", f"refs/heads/{branch}"]):
        run_git_write(common_dir, main, ["worktree", "prune"])
        run_git_write(common_dir, main, ["update-ref", "-d", f"refs/heads/{branch}", tip])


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
