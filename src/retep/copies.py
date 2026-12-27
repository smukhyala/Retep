"""Sets aside the copies of projects that finished jobs left, once all in them is elsewhere too.

Nothing is deleted here: see isolation.set_aside. The checks are for the person, who deletes the
folder later and should not have to look through it.
"""

import importlib.util
import os
import stat
from dataclasses import replace
from pathlib import Path

import psutil

from retep import isolation, jobwork, landing, metadata, paths, waiting
from retep.gitio import GitError, run_git, run_git_write
from retep.jobinput import JobError
from retep.jobstore import JobStore
from retep.models import Job, Project
from retep.store import Store

FINISHED = ["succeeded", "failed", "cancelled"]
BLOCK = 512  # what st_blocks counts in, whatever the disk uses
MOST_COMMITS = 100  # how far back squashed work is looked for

PROJECT_GONE = "its project was moved or is missing"
LINK = "it is now a link"
IN_USE = "a program is working in it"
OTHER_BRANCH = "another branch or commit is checked out in it"
UNCOMMITTED = "it has changes that are not committed"
SUBMODULES = "its project has submodules"
NOT_MERGED = "its work is not merged"
NOT_PULLED = "not all its work is in your folder yet; git pull there may help"
PLAN = "it can go on once its plan has reset"
UNREADABLE = "it cannot be read"
NOT_GITS = "its .git is not the file that git made"
IGNORED = "git ignores files in it that your own folder does not have, or not the same: "

METADATA = "it has Finder tags, permissions or other details that your own folder does not have, on "
MAX_NAMED = 3
CHUNK = 1 << 20  # bytes compared at once


def left_copies(jobs: JobStore, store: Store) -> list[dict]:
    """Return the copies that finished jobs left, as GET /copies has them, oldest first."""
    projects = {}
    for project in store.projects():
        projects[project.id] = project
    busy = _places_in_use()
    result = []
    for job in jobs.jobs_in(FINISHED):
        if job.worktree is None or not job.worktree.is_dir():
            continue
        result.append(
            {
                "id": job.id,
                "project_name": job.project_name,
                "prompt": job.prompt,
                "state": job.state,
                "size": size_of(job.worktree),
                "kept": _why_kept(job, projects.get(job.project_id), busy),
            }
        )
    return result


def set_aside(job: Job, project: Project) -> tuple[Path, str | None]:
    """Move a finished job's worktree away, or raise JobError if it has to stay.

    Returns its new place and, if something came into it at the last moment, what to look for.
    """
    if job.state not in FINISHED:
        raise JobError(f"Job {job.id} is {job.state}, so its copy stays.")
    if job.worktree is None or not job.worktree.exists():
        raise JobError(f"Job {job.id} has no copy to clear.")
    reason = _why_kept(job, project, _places_in_use())
    if reason is not None:
        raise JobError(f"The copy of job {job.id} stays: {reason}.")
    try:
        target = isolation.set_aside(jobwork.workspace_of(job), project.path)
    except isolation.IsolationError as error:
        raise JobError(f"The copy of job {job.id} stays: {error}") from error
    return target, _why_kept(replace(job, worktree=target), project, _places_in_use())


def folders_set_aside() -> dict:
    """Return where the folders are that were set aside, how many, and their size."""
    root = paths.set_aside_root()
    count = 0
    if root.is_dir():
        count = len(os.listdir(root))
    return {"folder": str(root), "count": count, "size": size_of(root) if count else 0}


def size_of(folder: Path) -> int:
    """Return the bytes a folder takes on the disk. What cannot be read counts as nothing."""
    total = 0
    linked = set()
    waiting = [folder]
    while waiting:
        try:
            with os.scandir(waiting.pop()) as entries:
                for entry in entries:
                    about = entry.stat(follow_symlinks=False)
                    if entry.is_dir(follow_symlinks=False):
                        waiting.append(entry.path)
                    elif about.st_nlink > 1:
                        if (about.st_dev, about.st_ino) in linked:
                            continue
                        linked.add((about.st_dev, about.st_ino))
                    total += about.st_blocks * BLOCK
        except OSError:
            continue
    return total


def _why_kept(job: Job, project: Project | None, busy: list[str]) -> str | None:
    """Return why a job's copy has to stay, or None if nothing in it could be lost."""
    copy = job.worktree
    if copy.is_symlink():
        return LINK
    if project is None or project.missing or not job.git_dir.is_dir() or not project.path.is_dir():
        return PROJECT_GONE
    if waiting.told(job) is not None:
        return PLAN
    for name in {str(copy), str(copy.resolve())}:
        for place in busy:
            # An argument can have something before the path, as in --folder=/path.
            if place.endswith(name) or name + "/" in place:
                return IN_USE
    try:
        # By the job's own git data, because the agent may have changed what .git names.
        head = run_git_write(job.git_dir, copy, ["rev-parse", "--symbolic-full-name", "HEAD"])
        if head.strip() != f"refs/heads/{job.branch}":
            return OTHER_BRANCH
        for entry in run_git_write(job.git_dir, copy, ["ls-files", "--stage", "-z"]).split("\0"):
            if entry.startswith(isolation.GITLINK_MODE):
                return SUBMODULES
        status = ["status", "--porcelain", "-z", "--untracked-files=all", "--no-renames"]
        if run_git_write(job.git_dir, copy, status):
            return UNCOMMITTED
        if not _is_merged(project.path, job):
            # Such as a pull request that was merged on GitHub.
            return NOT_PULLED if job.has_landed() else NOT_MERGED
        link = copy / ".git"
        if link.is_symlink() or not link.is_file() or not _leads_to(link, job.git_dir):
            return NOT_GITS
        own = _only_here(job, project.path)
        if own:
            more = " and more" if len(own) > MAX_NAMED else ""
            return IGNORED + ", ".join(own[:MAX_NAMED]) + more
        marked = _own_metadata(copy, project.path)
        if marked is not None:
            return METADATA + marked
    except (GitError, OSError):
        return UNREADABLE
    return None


def _leads_to(link: Path, git_dir: Path) -> bool:
    """Say whether a worktree's .git file has only what git wrote there."""
    kind, _, place = link.read_text(encoding="utf-8", errors="replace").rstrip("\n").partition(": ")
    return kind == "gitdir" and (link.parent / place).resolve() == git_dir.resolve()


def _own_metadata(copy: Path, main: Path) -> str | None:
    """Return the first file or folder with metadata that git does not keep and the project lacks.

    That is also for files that are committed, and for the copy's own folder. Times are not looked at. Raises OSError if any
    cannot be read.
    """
    left = [copy]
    while left:
        here = left.pop()
        name = here.relative_to(copy)
        if here.is_dir() and not here.is_symlink():
            for inside in sorted(os.listdir(here), reverse=True):
                left.append(here / inside)
        found = metadata.of(here)
        if not found and metadata.has_usual_mode(here):
            continue
        there = main / name
        try:
            is_same = (
                (here == copy or _is_in_place(main, there))
                and here.lstat().st_mode == there.lstat().st_mode
                and found == metadata.of(there)
            )
        except (FileNotFoundError, NotADirectoryError):
            is_same = False
        if not is_same:
            return "the folder itself" if here == copy else str(name)
    return None


def _only_here(job: Job, main: Path) -> list[str]:
    """Return files that git ignores in a job's copy and that could not be had back.

    No name says that a tool can make a file again: people also keep notes in .cache, and a package
    in node_modules may have been changed by hand. So only the contents count. It stops once there
    are more than are named.
    """
    # A folder that is ignored as a whole comes as one name, ending in "/".
    ask = ["ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"]
    left = []
    for name in run_git_write(job.git_dir, job.worktree, ask).split("\0"):
        if name:
            left.append(name.rstrip("/"))
    left.reverse()
    found = []
    while left and len(found) <= MAX_NAMED:
        name = left.pop()
        here = job.worktree / name
        try:
            if here.is_dir() and not here.is_symlink():
                for inside in sorted(os.listdir(here), reverse=True):
                    left.append(f"{name}/{inside}")
            elif not _is_elsewhere(job.worktree, main, name) and not _is_compiled(here):
                found.append(name)
        except OSError:
            found.append(name)  # What cannot be read may be anything.
    return found


def _is_elsewhere(copy: Path, main: Path, name: str) -> bool:
    """Say whether the project's own folder surely has the same at the same place. Any doubt means no.

    A link counts only if it leads to the same from both places. Raises OSError if either
    cannot be read. _own_metadata compares what is not in the bytes.
    """
    here = copy / name
    there = main / name
    try:
        if not _is_in_place(main, there):
            return False
        ours = here.lstat()
        theirs = there.lstat()
        if stat.S_ISREG(ours.st_mode):
            return _is_same_file(here, there)
        if not stat.S_ISLNK(ours.st_mode) or not stat.S_ISLNK(theirs.st_mode):
            return False
        if os.readlink(here) != os.readlink(there):
            return False
        ours_leads_to = here.resolve(strict=True)
        theirs_leads_to = there.resolve(strict=True)
        root = copy.resolve()
        if not ours_leads_to.is_relative_to(root):
            return ours_leads_to == theirs_leads_to
        # Within the copy, as in node_modules/.bin. The project needs its own of the same.
        if theirs_leads_to != main.resolve() / ours_leads_to.relative_to(root):
            return False
        return _is_same_file(ours_leads_to, theirs_leads_to)
    except (FileNotFoundError, NotADirectoryError, RuntimeError):
        return False  # Such as a link that leads nowhere, or in a circle.


def _is_in_place(main: Path, there: Path) -> bool:
    """Say whether a path is in the project itself, and not behind a folder that is a link."""
    return there.parent.resolve(strict=True) == main.resolve() / there.parent.relative_to(main)


def _is_same_file(one: Path, other: Path) -> bool:
    """Say whether two are plain files, no links, with the same permissions and the same bytes."""
    about = one.lstat()
    about_other = other.lstat()
    if not stat.S_ISREG(about.st_mode) or about.st_mode != about_other.st_mode or about.st_size != about_other.st_size:
        return False
    # Not by filecmp, which remembers answers for as long as the daemon runs.
    with open(one, "rb") as first, open(other, "rb") as second:
        while True:
            part = first.read(CHUNK)
            if part != second.read(CHUNK):
                return False
            if not part:
                return True


def _is_compiled(file: Path) -> bool:
    """Say whether Python made this file from a source beside it, which is as it was then."""
    if file.is_symlink() or file.suffix != ".pyc" or file.parent.name != "__pycache__":
        return False
    try:
        about = Path(importlib.util.source_from_cache(str(file))).stat()
    except (ValueError, OSError):
        return False
    with open(file, "rb") as compiled:
        head = compiled.read(16)
    # Four bytes each: Python's version, how it is checked, and the source's time and size.
    made_from = (int(about.st_mtime) & 0xFFFFFFFF).to_bytes(4, "little") + (about.st_size & 0xFFFFFFFF).to_bytes(4, "little")
    return head[4:] == bytes(4) + made_from


def _is_merged(main: Path, job: Job) -> bool:
    """Say whether all that is on a job's branch is on a branch of the person's own.

    Job.landed_at is no proof of it: somebody may have committed to the branch since.
    """
    tip = run_git(main, ["rev-parse", "--verify", f"refs/heads/{job.branch}^{{commit}}"]).strip()
    if tip == job.base_commit:
        return True  # Nothing was committed on it.
    compare = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z"]
    changed = []
    names = []
    for name in run_git(main, [*compare, job.base_commit, tip]).split("\0"):
        if "\ufffd" in name:
            return False  # git could not find a name that is not text by what is left of it.
        if name:
            changed.append(name)
            names.append(":(top,literal)" + name)
    if landing.is_taken_over(main, replace(job, changed_files=changed)):
        return True
    if not names:
        return False
    refs = ["origin/HEAD"]
    # The person may have checked out the job's own commit, only to look at it.
    if landing.is_on_own_branch(main, "HEAD"):
        refs.insert(0, "HEAD")
    # After a squash, the same files may have been changed again.
    for ref in refs:
        try:
            since = ["rev-list", f"--max-count={MOST_COMMITS}", ref, "--not", job.base_commit, "--", *names]
            for commit in run_git(main, since).split():
                if not run_git(main, [*compare, commit, tip, "--", *names]):
                    return True
        except GitError:
            continue  # Such as a project without a remote.
    return False


def _places_in_use() -> list[str]:
    """Return the folders the person's programs work in, the files they have open, and their arguments.

    An editor often works elsewhere, but was started with the folder's name or has a file open.
    """
    found = []
    for process in psutil.process_iter():
        for ask in (_folder_of, _words_of, _files_of):
            try:
                found += ask(process)
            except (psutil.Error, OSError, SystemError):
                continue  # It ended, or belongs to somebody else.
    return found


def _folder_of(process: psutil.Process) -> list[str]:
    return [process.cwd()]


def _words_of(process: psutil.Process) -> list[str]:
    return process.cmdline()


def _files_of(process: psutil.Process) -> list[str]:
    paths = []
    for file in process.open_files():
        paths.append(file.path)
    return paths
