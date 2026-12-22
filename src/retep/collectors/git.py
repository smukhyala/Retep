"""Git facts."""

import time
from pathlib import Path

from retep.collectors.base import Context, ProjectCollector, register
from retep.gitio import GitError, run_git
from retep.models import Checkout, Fact, Project
from retep.paths import true_path
from retep.redact import redact

ACTIVE_SECONDS = 7 * 86400
WORKTREE_LIMIT = 10
COMMIT_LIMIT = 5
STATUS_SECONDS = 10
# All worktrees of one repository together, so that slow ones cannot hold up a refresh.
WORKTREES_SECONDS = 20
DETACHED = "(detached)"  # what git status calls the branch of a detached worktree


class GitCollector(ProjectCollector):
    """Collects branch, changes, commits and active worktrees."""

    name = "git"

    def collect(self, project: Project, context: Context) -> list[Fact]:
        """Return the project's git.* facts."""
        if project.kind != "git":
            return []
        if not _is_top(project.path):
            raise GitError(f"{redact(str(project.path))} is not a working folder of its own")
        head = _read_status(project.path)

        worktrees = 0
        active = []
        for checkout in project.checkouts:
            if checkout.is_main:
                continue
            worktrees += 1
            recent = context.now - checkout.last_active <= ACTIVE_SECONDS
            # A removed worktree has no .git file, and git would answer for an outer repository.
            if recent and (checkout.path / ".git").exists():
                active.append(checkout)
        active.sort(key=_last_active, reverse=True)
        head["worktrees"] = worktrees
        head["active_worktrees"] = len(active)

        facts = [_fact("git.head", project, 0, head, context)]
        if head["commit"] is not None:
            number = 0
            for commit in _read_commits(project.path):
                facts.append(_fact("git.commit", project, number, commit, context))
                number += 1
        number = 0
        detached = []
        deadline = time.monotonic() + WORKTREES_SECONDS
        for checkout in active[:WORKTREE_LIMIT]:
            value, commit = _read_worktree(checkout.path, deadline)
            facts.append(_fact("git.worktree", project, number, value, context))
            number += 1
            if value["branch"] == DETACHED and commit is not None:
                detached.append(commit)
        if head["commit"] is not None:
            detached.append(head["commit"])
        latest = _read_latest(project.path, detached)
        if latest is not None:
            facts.append(_fact("git.latest", project, 0, latest, context))
        return facts


def _is_top(path: Path) -> bool:
    """Say whether path is itself a working folder, not merely inside one."""
    if not (path / ".git").exists():
        return False
    top = run_git(path, ["rev-parse", "--show-toplevel"]).rstrip("\n")
    return true_path(Path(top)) == true_path(path)


def _read_status(path: Path, timeout: float = STATUS_SECONDS) -> dict:
    """Read branch, commit, changed file count and unpushed count."""
    args = ["status", "--porcelain=v2", "--branch", "--untracked-files=all", "-z"]
    # Looking inside a submodule would run the filters its own configuration names.
    args.append("--ignore-submodules=dirty")
    # Only exact renames: comparing contents could need files a partial clone lacks.
    args.append("--find-renames=100%")
    value = {"branch": None, "commit": None, "dirty": 0, "unpushed": None}
    entries = iter(run_git(path, args, timeout).split("\0"))
    worktrees = None
    for entry in entries:
        if entry.startswith("# branch.oid "):
            commit = entry.split(" ")[2]
            if commit != "(initial)":
                value["commit"] = commit
        elif entry.startswith("# branch.head "):
            value["branch"] = redact(entry.split(" ", 2)[2])
        elif entry.startswith("# branch.ab "):
            # "# branch.ab +<ahead> -<behind>", present only when the upstream exists.
            value["unpushed"] = int(entry.split(" ")[2])
        elif entry.startswith(("1 ", "u ")):
            value["dirty"] += 1
        elif entry.startswith("? "):
            # Git lists an untracked folder, ending "/", only when it is a repository
            # of its own. This repository's linked worktrees are not changes to it.
            if entry.endswith("/"):
                if worktrees is None:
                    worktrees = _read_worktree_paths(path)
                if true_path(path / entry[2:]) in worktrees:
                    continue
            value["dirty"] += 1
        elif entry.startswith("2 "):
            value["dirty"] += 1
            # A rename is followed by its old path as a separate field.
            next(entries, None)
    return value


def _read_worktree_paths(path: Path) -> set[Path]:
    """Return every working folder git has registered for this repository."""
    folders = set()
    for field in run_git(path, ["worktree", "list", "--porcelain", "-z"]).split("\0"):
        if field.startswith("worktree "):
            folders.add(true_path(Path(field.removeprefix("worktree "))))
    return folders


def _read_commits(path: Path) -> list[dict]:
    """Return the newest commits, newest first."""
    args = ["log", f"-{COMMIT_LIMIT}", "--no-show-signature", "-z", "--format=%ct%x00%s"]
    fields = run_git(path, args).split("\0")
    commits = []
    for start in range(0, len(fields) - 1, 2):
        commits.append({"subject": redact(fields[start + 1]), "at": float(fields[start])})
    return commits


def _read_latest(path: Path, others: list[str]) -> dict | None:
    """Return the newest commit among the tips of all local branches and the other commits.

    Its branch is None if only one of the others is that commit.
    """
    args = ["log", "-1", "--no-walk=sorted", "--no-show-signature"]
    args.extend(["--format=%ct%x00%S%x00%s", "--branches"])
    args.extend(others)
    try:
        output = run_git(path, args).rstrip("\n")
    except GitError:
        # One damaged branch must not cost the project its other facts.
        return None
    if not output:
        return None
    at, source, subject = output.split("\0", 2)
    branch = None
    if source not in others:
        branch = redact(source.removeprefix("refs/heads/"))
    return {"subject": redact(subject), "at": float(at), "branch": branch}


def _read_worktree(path: Path, deadline: float) -> tuple[dict, str | None]:
    """Describe one worktree and return its commit.

    One not read in time or at all has an unknown branch, count and commit.
    """
    value = {"path": redact(str(path)), "branch": None, "dirty": None}
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return value, None
    try:
        status = _read_status(path, min(STATUS_SECONDS, remaining))
    except GitError:
        return value, None
    value["branch"] = status["branch"]
    value["dirty"] = status["dirty"]
    return value, status["commit"]


def _last_active(checkout: Checkout) -> float:
    return checkout.last_active


def _fact(kind: str, project: Project, number: int, value: dict, context: Context) -> Fact:
    return Fact(
        id=f"{kind}:{project.id}:{number}",
        project_id=project.id,
        collector=GitCollector.name,
        kind=kind,
        value=value,
        source="git",
        observed_at=context.now,
    )


register(GitCollector())
