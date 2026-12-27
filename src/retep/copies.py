"""Clears the copies of projects that finished jobs left, once nothing in them can be lost."""

import os
from dataclasses import replace
from pathlib import Path

import psutil

from retep import isolation, landing, waiting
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
UNREADABLE = "git cannot read it"


def left_copies(jobs: JobStore, store: Store) -> list[dict]:
    """Return the copies that finished jobs left, as GET /copies has them, oldest first."""
    projects = {}
    for project in store.projects():
        projects[project.id] = project
    busy = _working_folders()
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


def remove(job: Job, project: Project) -> None:
    """Remove a finished job's worktree, or raise JobError if anything in it could be lost."""
    if job.state not in FINISHED:
        raise JobError(f"Job {job.id} is {job.state}, so its copy stays.")
    if job.worktree is None or not job.worktree.exists():
        raise JobError(f"Job {job.id} has no copy to clear.")
    reason = _why_kept(job, project, _working_folders())
    if reason is not None:
        raise JobError(f"The copy of job {job.id} stays: {reason}.")
    try:
        # Without --force, git looks once more, and refuses a copy that somebody locked.
        run_git_write(job.common_dir, project.path, ["worktree", "remove", str(job.worktree)])
    except GitError as error:
        raise JobError(f"The copy of job {job.id} stays: {error}") from error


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


def _why_kept(job: Job, project: Project | None, busy: list[Path]) -> str | None:
    """Return why a job's copy has to stay, or None if nothing in it could be lost."""
    copy = job.worktree
    if copy.is_symlink():
        return LINK
    if project is None or project.missing or not job.git_dir.is_dir() or not project.path.is_dir():
        return PROJECT_GONE
    if waiting.told(job) is not None:
        return PLAN
    real = copy.resolve()
    for folder in busy:
        if folder.is_relative_to(real):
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
    except GitError:
        return UNREADABLE
    return None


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


def _working_folders() -> list[Path]:
    """Return the folder that each of the person's programs works in."""
    found = []
    for process in psutil.process_iter(["cwd"]):
        if process.info["cwd"]:
            found.append(Path(process.info["cwd"]))
    return found
