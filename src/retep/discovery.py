"""Finds projects and their checkouts."""

from pathlib import Path

from retep.config import Config
from retep.models import FoundProject, Project

SKIP_DIRS = frozenset(
    [
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "site-packages",
        ".next",
        "build",
        "dist",
        "target",
        "Pods",
    ]
)


def discover(config: Config, session_dirs: list[Path]) -> list[FoundProject]:
    """Return every project under the roots, plus config.extra paths and session folders."""
    raise NotImplementedError


def project_for(path: Path, projects: list[Project]) -> Project | None:
    """Return the project whose checkout most closely contains path, or None."""
    raise NotImplementedError
