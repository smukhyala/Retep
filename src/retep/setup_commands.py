"""Proposes the command that installs a project's dependencies."""

from pathlib import Path


def propose(folder: Path) -> str | None:
    """Return one shell command that suits the lockfiles in folder, or None."""
    raise NotImplementedError
