"""Notices when the person has taken over a job's work, so that nobody asks to review it again.

Git on this Mac is asked, and changes nothing. For a job with a pull request, GitHub is asked too.
"""

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from retep import github
from retep.gitio import GitError, run_git
from retep.jobstore import JobStore
from retep.models import Job
from retep.store import Store

LOOK_SECONDS = 30.0
PULLS_SECONDS = 900.0
CLOSE_SECONDS = 2.0
# review offers the work of these. Others may go on.
STATES = ["succeeded", "failed", "cancelled"]
DAYS = 30  # work that ended longer ago is not looked for any more

log = logging.getLogger(__name__)


def is_taken_over(folder: Path, job: Job) -> bool:
    """Say whether a job's work is on a branch that is not Retep's.

    Either its commit is there, or, as after a squash or a rebase, every file it changed is the
    same there as the job left it.
    """
    try:
        tip = run_git(folder, ["rev-parse", "--verify", "--quiet", f"refs/heads/{job.branch}^{{commit}}"]).strip()
        if tip == job.base_commit:
            return False  # Its commit was undone, perhaps to make another of the changes.
        if is_on_own_branch(folder, tip):
            return True
        # A commit that changes nothing would be the same everywhere.
        names = []
        for name in job.changed_files:
            names.append(":(top,literal)" + name)
        refs = ["origin/HEAD"]
        # The person may have checked out the job's own commit, only to look at it.
        if is_on_own_branch(folder, "HEAD"):
            refs.insert(0, "HEAD")
        for ref in refs:
            if _differs(folder, job.base_commit, tip, names) and not _differs(folder, ref, tip, names):
                return True
    except GitError:
        # Such as a branch that was deleted. Not knowing is no change.
        return False
    return False


def is_on_own_branch(folder: Path, commit: str) -> bool:
    """Say whether a commit is on a branch that is not Retep's."""
    own = ["--exclude=retep/*", "--branches", "--exclude=*/retep/*", "--remotes"]
    return run_git(folder, ["rev-list", "--max-count=1", commit, "--not", *own]).strip() == ""


def _differs(folder: Path, one: str, other: str, names: list[str]) -> bool:
    args = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", one, other, "--", *names]
    return run_git(folder, args).strip() != ""


class Landing:
    """Looks at finished jobs in the background, and notes those whose work was taken over."""

    def __init__(self, jobs: JobStore, store: Store, merged: Callable[[str], bool] = github.is_merged):
        """merged says whether the pull request at an address was merged, or raises GitHubError."""
        self._jobs = jobs
        self._store = store
        self._merged = merged
        self._next_pulls = 0.0
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Begin looking, in the background."""
        self._thread = threading.Thread(target=self._loop, name="retep-landing", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop looking. A slow look is left to end with the process."""
        self._closing.set()
        if self._thread is not None:
            self._thread.join(CLOSE_SECONDS)

    def look(self, now: float) -> None:
        """Look at every finished job whose work still waits."""
        folders = {}
        for project in self._store.projects():
            if not project.missing:
                folders[project.id] = project.path
        ask_github = now >= self._next_pulls
        if ask_github:
            self._next_pulls = now + PULLS_SECONDS
        for job in self._jobs.own_jobs_in(STATES):
            if not job.changed_files or job.branch is None or job.has_landed():
                continue
            if (job.finished_at or 0) < now - DAYS * 86400:
                continue
            taken = job.project_id in folders and is_taken_over(folders[job.project_id], job)
            # Once seen as merged, it says nothing about what the job did later.
            if not taken and ask_github and job.pull_request is not None and job.landed_at is None:
                try:
                    taken = self._merged(job.pull_request)
                except github.GitHubError:
                    ask_github = False  # The others would fail in the same way.
            if taken:
                self._jobs.update_job(job.id, landed_at=now)

    def _loop(self) -> None:
        while True:
            try:
                self.look(time.time())
            except Exception:
                log.exception("looking for merged work failed")
            if self._closing.wait(LOOK_SECONDS):
                return
