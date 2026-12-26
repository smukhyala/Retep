"""What a job does with its copy of a project: checks what is in it, and saves the work."""

import logging
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from retep import attemptfiles, isolation, paths
from retep.gitio import GitError
from retep.isolation import IsolationError, Workspace
from retep.models import Job, Project
from retep.redact import redact

log = logging.getLogger(__name__)

# Names that hardly ever belong to anything but a secret. Those in redact.SECRET_NAMES also
# match ordinary source files, such as tokenizer.py.
CERTAIN_SECRETS = [".env", ".env.*", "*.pem", "*.key"]
EXAMPLES = ["*.example", "*.sample", "*.template"]
SHOWN_NAMES = 3


def warnings(workspace: Workspace, setup_command: str | None) -> str | None:
    """Return what the person should know about a new copy, or None."""
    found = []
    source = None
    tracked = []
    try:
        if setup_command is not None:
            source = isolation.unreviewed_job(workspace)
        tracked = isolation.tracked_files(workspace)
    except IsolationError:
        log.exception("%s could not be checked", workspace.path)
        found.append("Warning: Retep could not check what this starts from.")
    if source is not None:
        found.append(
            f"Warning: this starts from the work of job {source}, which is on no branch of"
            " your own, and the setup command runs that code outside the agent's limits."
        )
    names = []
    for name in tracked:
        if _is_certain_secret(name):
            names.append(name)
    if names:
        listed = ", ".join(names[:SHOWN_NAMES])
        if len(names) > SHOWN_NAMES:
            listed += f" and {len(names) - SHOWN_NAMES} more"
        found.append(f"Warning: the agent can read these files, which are committed: {listed}.")
    if not found:
        return None
    return " ".join(found)


def check_reviewed(job: Job) -> None:
    """Raise IsolationError if a job starts from the work of another that nobody took over.

    The setup command runs the code it finds, without a sandbox. A job file that starts from
    what an earlier one had an agent write would decide what that is. The commit counts, not
    the name it was asked for by. If it cannot be checked, that raises IsolationError too.
    """
    source = isolation.unreviewed_job(_workspace(job))
    if source is not None:
        raise IsolationError(
            f"This starts from the work of job {source}, which is on no branch of your own."
            " The project's setup command would run that code outside the agent's limits, so"
            " a job from the phone cannot start there. Review and merge that work first."
        )


def add_note(note: str | None, sentence: str) -> str:
    """Return a job's note with one more sentence."""
    if not note:
        return sentence
    return f"{note} {sentence}"


def keep(job: Job) -> tuple[list[str], str | None]:
    """Save what an agent did. Return the changed files and the job's note, with any trouble."""
    if job.worktree is None:
        return job.changed_files, job.note
    try:
        return _save(job), job.note
    except (IsolationError, GitError, OSError) as problem:
        log.exception("the work of job %s could not be saved", job.id)
        reason = attemptfiles.one_line(str(problem))
        sentence = f"The worktree has changes that are not saved: {reason}"
        return job.changed_files, add_note(job.note, sentence)


def after_move(job: Job, project: Project) -> dict:
    """Return the new places of a job's git data if its project has moved, else nothing.

    The worktree and the repository name each other by path, so both are told as well.
    """
    if job.worktree is None or job.common_dir.is_dir():
        return {}
    return isolation.repair(_workspace(job), project)


def discard(job: Job, main: Path) -> None:
    """Save the latest changes to diff.patch, then remove the job's worktree and branch.

    Raises IsolationError, and removes nothing, if the changes cannot be saved first.
    """
    if job.worktree.is_symlink():
        raise IsolationError("The worktree is now a link, so Retep does not remove it.")
    if job.worktree.is_dir():
        try:
            _save(job)
        except (GitError, OSError) as error:
            raise IsolationError(f"The latest changes could not be saved first: {error}") from error
    isolation.remove(_workspace(job), main)


def _save(job: Job) -> list[str]:
    """Commit what an agent did, write the diff, and return the names of changed files."""
    if job.worktree.is_symlink():
        # An agent may have put it there. What it leads to is not the job's.
        raise IsolationError("The worktree is now a link.")
    workspace = _workspace(job)
    title = ""
    lines = job.prompt.strip().splitlines()
    if lines:
        # A pull request makes it public.
        title = redact(lines[0])[:60]
    isolation.commit(workspace, f"Retep job {job.id}: {title}")
    return isolation.write_diff(workspace, paths.job_folder(job.id) / "diff.patch")


def _workspace(job: Job) -> Workspace:
    return Workspace(
        path=job.worktree,
        branch=job.branch,
        base_ref=job.base_ref,
        base_commit=job.base_commit,
        common_dir=job.common_dir,
        git_dir=job.git_dir,
        uncommitted=job.uncommitted,
    )


def _is_certain_secret(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    for pattern in EXAMPLES:
        if fnmatchcase(name, pattern):
            return False
    for pattern in CERTAIN_SECRETS:
        if fnmatchcase(name, pattern):
            return True
    return False
