"""Shared fixtures and helpers.

Fixtures are requested by name: `retep_home`, `short_home`, `store`, `jobs`, `fake_agent`.
Helpers are plain functions: `from conftest import git, make_script, make_repo, make_project,
make_job, make_context`. What the fake agent can do is described in fake_agent.py.
"""

import os
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from fake_agent import FakeAgent

from retep import keychain, paths, setupcheck
from retep.agents import base as agents_base
from retep.collectors import base as collectors_base
from retep.collectors.base import Context
from retep.config import Config
from retep.jobstore import JobStore
from retep.models import Checkout, Job, Project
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


# Tests leave threads behind on purpose, and one may go on after its test's own RETEP_HOME is
# gone. What it then writes must not reach the person's real ~/.retep.
AFTER_TESTS = tempfile.mkdtemp(prefix="retep-after-tests-")
os.environ["RETEP_HOME"] = AFTER_TESTS
# Nor may a command under test start a daemon that would outlive it.
os.environ["RETEP_NO_AUTOSTART"] = "1"


def pytest_unconfigure():
    shutil.rmtree(AFTER_TESTS, ignore_errors=True)


@pytest.fixture(autouse=True)
def isolated_machine(tmp_path_factory, monkeypatch):
    """Point HOME, RETEP_HOME and /private/tmp at temporary folders, outside the test's own tmp_path."""
    base = tmp_path_factory.mktemp("machine")
    (base / "short").mkdir()
    monkeypatch.setattr(paths, "SHORT_TEMPORARY", base / "short")
    user_home = base / "user"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("RETEP_HOME", str(base / "retep"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in LEAKY_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def secrets(monkeypatch) -> dict[str, str]:
    """Stands in for the person's real Keychain, which no test may touch."""
    kept = {}
    monkeypatch.setattr(keychain, "save", kept.__setitem__)
    monkeypatch.setattr(keychain, "load", kept.get)
    monkeypatch.setattr(keychain, "delete", lambda name: kept.pop(name, None))
    return kept


@pytest.fixture(autouse=True)
def isolated_registries(monkeypatch):
    """Undo any collector, reasoner or agent that a test registers."""
    monkeypatch.setattr(agents_base, "_agents", dict(agents_base._agents))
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


@pytest.fixture
def jobs(retep_home):
    """An empty job store, on the same database as `store`."""
    opened = JobStore(paths.db_path())
    yield opened
    opened.close()


@pytest.fixture(autouse=True)
def fresh_setup_checks(monkeypatch):
    """A daemon that ended in one test leaves no check refused in the next."""
    monkeypatch.setattr(setupcheck, "_closing", False, raising=False)
    monkeypatch.setattr(setupcheck, "_running", {})


@pytest.fixture
def fake_agent(isolated_registries, tmp_path_factory):
    """A registered agent named "fake". Whatever it started is ended after the test."""
    agent = FakeAgent(tmp_path_factory.mktemp("fake-agent"))
    agents_base.register(agent)
    yield agent
    agent.kill_all()


def git(path: Path, *args: str) -> str:
    """Run any git command, including ones that write, in a test repository."""
    command = ["git", "-C", str(path)]
    command.extend(args)
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    return result.stdout.strip()


@contextmanager
def open_git(*options: str, cwd: Path | None = None, command: str = "update-ref --stdin", says: str = "start"):
    """Have a git open that waits for more to do. When this is entered, it has answered once."""
    words = ["git", *options, *command.split()]
    working = subprocess.Popen(words, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        working.stdin.write(f"{says}\n".encode())
        working.stdin.flush()
        assert working.stdout.readline()
        yield working
    finally:
        working.stdin.close()
        working.wait(10)
        working.stdout.close()


def make_script(path: Path, body: str) -> Path:
    """Write a small shell program that stands in for a real one."""
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return path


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


def someone_elses_branch(repo: Path) -> str:
    """Make origin/feature, with a commit that is on no branch of the person's, and return the commit."""
    commit = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "From somebody else")
    git(repo, "update-ref", "refs/remotes/origin/feature", commit)
    return commit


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


def make_job(job_id: str = "7f3a01", **fields) -> Job:
    """Build a Job record. By default it is an edit job of project "app", queued now."""
    values = {
        "id": job_id,
        "project_id": "project-1",
        "project_name": "app",
        "prompt": "Fix the tests",
        "agent": "fake",
        "profile": "edit",
        "origin": "cli",
        "machine": "local",
        "state": "queued",
        "created_at": time.time(),
    }
    values.update(fields)
    return Job(**values)


def make_context(
    projects: list[Project], now: float | None = None, config: Config | None = None
) -> Context:
    """Build a Context. By default now is the current time and config has no roots."""
    if now is None:
        now = time.time()
    if config is None:
        config = Config(roots=[], exclude=[])
    return Context(config=config, projects=projects, now=now)
