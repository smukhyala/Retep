"""What a job does with its copy of a project: checks what is in it, and saves the work."""

import logging
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from retep import attemptfiles, isolation, jobinput, paths
from retep.gitio import GitError, run_git
from retep.isolation import IsolationError, Workspace
from retep.models import NOTE_MADE_BY_SETUP, Job
from retep.redact import redact

log = logging.getLogger(__name__)
# Where a folder is that Retep has no more use for.
ASIDE = "The folder is now {}. Retep deletes nothing in it. Look into it before you do."
SPARSE = "Its copy lacks some of the project's files, because of a sparse checkout."

# Names that hardly ever belong to anything but a secret. Those in redact.SECRET_NAMES also
# match ordinary source files, such as tokenizer.py.
CERTAIN_SECRETS = [".env", ".env.*", "*.pem", "*.key"]
EXAMPLES = ["*.example", "*.sample", "*.template"]
SHOWN_NAMES = 3
NOT_SAVED = "The worktree has changes that are not saved: "


def warnings(workspace: Workspace) -> str | None:
    """Return what the person should know about a new copy, or None."""
    found = []
    tracked = []
    try:
        tracked = isolation.tracked_files(workspace)
    except IsolationError:
        log.exception("%s could not be checked", workspace.path)
        found.append("Warning: Retep could not check what this starts from.")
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


def why_no_setup(job: Job, main: Path) -> str | None:
    """Return why setup may not run for a job that the person started, or None if it may.

    The setup command runs the code it finds, without a sandbox. So the commit has to be the
    person's own, or the very one they said yes to. The name it was asked for by does not count.
    """
    try:
        if isolation.is_own(main, job.base_commit):
            return None
        if job.setup_commit is not None and job.setup_commit == job.base_commit:
            return None
        source = isolation.job_behind(main, job.base_commit)
    except IsolationError:
        log.exception("the start of job %s could not be checked", job.id)
        return "Retep could not check whose code this starts from"
    if source is not None:
        return f"this starts from the work of job {source}, which is on no branch of your own"
    return f"this starts from commit {job.base_commit[:7]}, which is not on a branch of your own"


def check_reviewed(job: Job, main: Path) -> None:
    """Raise IsolationError if a job that nobody watches starts from code that is not the person's.

    A job file that starts from what somebody else pushed, or an earlier job had an agent write,
    would decide what setup runs. If it cannot be checked, that raises IsolationError too.
    """
    if isolation.is_own(main, job.base_commit):
        return
    source = isolation.job_behind(main, job.base_commit)
    if source is None:
        raise IsolationError(
            f"This starts from commit {job.base_commit[:7]}, which is not on a branch of your own."
            " The project's setup command would run its code outside the agent's limits, so"
            " no job from the phone or the to-do list starts there by itself. Merge it first,"
            " or start the job with: retep run"
        )
    raise IsolationError(
        f"This starts from the work of job {source}, which is on no branch of your own."
        " The project's setup command would run that code outside the agent's limits, so"
        " no job from the phone or the to-do list starts there by itself. Review and merge"
        " that work first."
    )


def waits_for_own_start(main: Path, commit: str) -> bool:
    """Say whether check_reviewed would refuse a job at this commit for a reason that can pass.

    The person may check out a branch of their own again, or git may answer the next time. The
    work of an earlier job is no such reason: it waits for a review.
    """
    try:
        return not isolation.is_own(main, commit) and isolation.job_behind(main, commit) is None
    except IsolationError:
        log.exception("whose commit is checked out in %s could not be checked", main)
        return True


def add_note(note: str | None, sentence: str) -> str:
    """Return a job's note with one more sentence."""
    if not note:
        return sentence
    return f"{note} {sentence}"


def save(job: Job) -> tuple[list[str], str | None]:
    """Save what an agent did. Return the changed files and the job's note, or raise IsolationError."""
    if job.worktree is None:
        return job.changed_files, job.note
    try:
        files = _save(job)
    except (GitError, OSError) as problem:
        raise IsolationError(str(problem)) from problem
    if job.parent_id is None:
        return files, job.note
    return files, _with_unseen(job)


def keep(job: Job) -> tuple[list[str], str | None]:
    """As save, but if the work cannot be saved, the note says so."""
    try:
        return save(job)
    except IsolationError as problem:
        log.error("the work of job %s could not be saved: %s", job.id, attemptfiles.where(problem))
        return job.changed_files, add_note(job.note, not_saved(job, problem))


def not_saved(job: Job, problem: Exception) -> str:
    """Return the sentences on work that could not be saved: why, and where it is."""
    reason = attemptfiles.one_line(str(problem)).rstrip(".")
    return f"{NOT_SAVED}{reason}. They are in {job.worktree}."


def _with_unseen(job: Job) -> str | None:
    """Return the note of a team's agent, with what its changes and its copy leave out."""
    workspace = workspace_of(job)
    sentences = []
    try:
        left_out, named = isolation.left_as_made(workspace, jobinput.made_by_setup(job.id))
        if left_out:
            sentences.append(NOTE_MADE_BY_SETUP.format(named))
        if isolation.is_sparse(workspace):
            sentences.append(SPARSE)
    except IsolationError as error:
        log.error("what the work of job %s leaves out could not be listed: %s", job.id, attemptfiles.where(error))
    note = job.note
    for sentence in sentences:
        # Work is saved again after a crash.
        if note is None or sentence not in note:
            note = add_note(note, sentence)
    return note


def discard(job: Job, main: Path, has_work: bool = True) -> str:
    """Save the latest changes to diff.patch, set the worktree aside, and rename the branch.

    Returns a sentence on where it all is, for the job's note. Raises IsolationError, and
    changes nothing, if the changes cannot be saved first or the worktree has to stay. Without
    has_work no agent of a team has worked in it, and maybe it is not where one was to start. A
    diff would then show the work of others as undone, so none is written. Without a worktree,
    which is set aside already, only the branch is left to rename.
    """
    told = "Its work was discarded. A copy of the changes is in diff.patch."
    if not has_work:
        told = "It was discarded before an agent worked in its copy."
    if job.worktree is not None and job.worktree.is_symlink():
        raise IsolationError("The worktree is now a link, so Retep does not remove it.")
    if job.worktree is not None and job.worktree.is_dir():
        try:
            if has_work:
                _save(job)
        except (GitError, OSError) as error:
            raise IsolationError(f"The latest changes could not be saved first: {error}") from error
        try:
            told += f" {ASIDE.format(isolation.set_aside(workspace_of(job), main))}"
        except IsolationError as error:
            raise IsolationError(f"The worktree of job {job.id} stays: {error}") from error
    try:
        if run_git(main, ["for-each-ref", f"refs/heads/{job.branch}"]):
            name = isolation.retire_branch(job.common_dir, main, job.branch)
            told += f" Its commits are on the branch {name}."
    except GitError as error:
        # The worktree has moved, so the job is discarded either way.
        told += f" The branch {job.branch} stays: {attemptfiles.one_line(str(error))}"
    return told


def has_branch(main: Path, branch: str) -> bool:
    """Say whether a project still has a job's branch, or whether that cannot be told."""
    try:
        return bool(run_git(main, ["for-each-ref", f"refs/heads/{branch}"]))
    except GitError:
        return True


def _save(job: Job) -> list[str]:
    """Commit what an agent did, write the diff, and return the names of changed files."""
    if job.worktree.is_symlink():
        # An agent may have put it there. What it leads to is not the job's.
        raise IsolationError("The worktree is now a link.")
    workspace = workspace_of(job)
    if not workspace.git_dir.is_dir():
        raise isolation.lost_git_data(workspace, job.project_name)
    title = ""
    lines = job.prompt.strip().splitlines()
    if lines:
        # A pull request makes it public.
        title = redact(lines[0])[:60]
    made = jobinput.made_by_setup(job.id)
    isolation.commit(workspace, f"Retep job {job.id}: {title}", made)
    return isolation.write_diff(workspace, paths.job_folder(job.id) / "diff.patch", made)


def workspace_of(job: Job) -> Workspace:
    """Return a job's worktree as isolation takes it."""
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
