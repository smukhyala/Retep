"""Gives each job its own copy of a project, and collects what changed in it."""

from dataclasses import dataclass
from pathlib import Path

from retep.models import Project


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
    raise NotImplementedError


def commit(workspace: Workspace, message: str) -> str | None:
    """Commit everything in the workspace and return the commit, or None without changes."""
    raise NotImplementedError


def write_diff(workspace: Workspace, target: Path) -> list[str]:
    """Write the changes since the base commit to target and return the changed file names."""
    raise NotImplementedError
