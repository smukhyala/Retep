"""Shared fixtures and helpers.

Fixtures are requested by name: `retep_home`, `short_home`, `store`.
Helpers are plain functions: `from conftest import git, make_repo, make_project, make_context`.
"""

import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from retep import paths
from retep.collectors import base as collectors_base
from retep.collectors.base import Context
from retep.config import Config
from retep.models import Checkout, Project
from retep.reasoner import base as reasoner_base
from retep.store import Store

LEAKY_VARIABLES = [
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_WORK_TREE",
    "XDG_CONFIG_HOME",
]


@pytest.fixture(autouse=True)
def isolated_machine(tmp_path_factory, monkeypatch):
    """Point HOME and RETEP_HOME at temporary folders, outside the test's own tmp_path."""
    base = tmp_path_factory.mktemp("machine")
    user_home = base / "user"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("RETEP_HOME", str(base / "retep"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in LEAKY_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def isolated_registries(monkeypatch):
    """Undo any collector or reasoner that a test registers."""
    monkeypatch.setattr(collectors_base, "_collectors", dict(collectors_base._collectors))
    monkeypatch.setattr(reasoner_base, "_reasoners", dict(reasoner_base._reasoners))


@pytest.fixture
def retep_home(isolated_machine) -> Path:
    """The temporary RETEP_HOME."""
    return paths.home()


@pytest.fixture
def short_home(isolated_machine, monkeypatch):
    """A RETEP_HOME short enough for a Unix socket (macOS allows 104 bytes)."""
    folder = Path(tempfile.mkdtemp(prefix="retep-", dir="/tmp"))
    monkeypatch.setenv("RETEP_HOME", str(folder))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def store(retep_home):
    """An empty store in the temporary RETEP_HOME."""
    opened = Store(paths.db_path())
    yield opened
    opened.close()


def git(path: Path, *args: str) -> str:
    """Run any git command, including ones that write, in a test repository."""
    command = ["git", "-C", str(path)]
    command.extend(args)
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def make_repo(path: Path, commit: bool = True) -> Path:
    """Create a repository on branch main, with one committed README.md unless commit is False."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    # After a commit, git may tidy up in the background, and remove a worktree half made by hand.
    git(path, "config", "maintenance.auto", "false")
    git(path, "config", "gc.auto", "0")
    if commit:
        (path / "README.md").write_text("# " + path.name + "\n")
        git(path, "add", "README.md")
        git(path, "commit", "--quiet", "-m", "Initial commit")
    return path


def make_project(
    path: Path,
    project_id: str = "project-1",
    kind: str = "git",
    checkouts: list[Checkout] | None = None,
) -> Project:
    """Build a Project record. By default its only checkout is path, active now."""
    if checkouts is None:
        checkouts = [Checkout(path=path, is_main=True, last_active=time.time())]
    return Project(
        id=project_id,
        name=path.name,
        kind=kind,
        path=path,
        remote_hint=None,
        checkouts=checkouts,
        missing=False,
    )


def make_context(
    projects: list[Project], now: float | None = None, config: Config | None = None
) -> Context:
    """Build a Context. By default now is the current time and config has no roots."""
    if now is None:
        now = time.time()
    if config is None:
        config = Config(roots=[], exclude=[])
    return Context(config=config, projects=projects, now=now)
