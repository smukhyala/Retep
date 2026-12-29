"""A machine for tests of the runner: projects, stores, the fake agent and a runner."""

import json
import time
from pathlib import Path

import psutil
from conftest import git, make_repo
from fake_agent import FakeAgent

from retep import paths, processes, runner
from retep.agents import base as agents_base
from retep.config import Config
from retep.jobstore import JobStore
from retep.models import Checkout, FoundProject, JobRequest
from retep.processes import ProcessRecord
from retep.runner import Runner
from retep.team.engine import Engine


class World:
    """A machine with an allowed repository "app", a folder "notes", and a runner."""

    def __init__(self, folder: Path, store, jobs: JobStore, agent: FakeAgent):
        self.store = store
        self.jobs = jobs
        self.agent = agent
        self.config = Config(roots=[], exclude=[], default_agent="fake")
        self.repo = make_repo(folder / "app")
        self.notes = folder / "notes"
        self.notes.mkdir()
        (self.notes / "README.md").write_text("Notes\n")
        found = []
        for kind, path in [("git", self.repo), ("folder", self.notes)]:
            checkouts = [Checkout(path=path, is_main=True, last_active=time.time())]
            found.append(FoundProject(str(path), kind, path, None, checkouts))
        store.sync_projects(found)
        self.ids = {}
        for project in store.projects():
            self.ids[project.name] = project.id
            jobs.allow(project.id, None)
        self.runner = Runner(store, jobs, self.config)

    def submit(self, prompt: str, project: str = "app", **fields):
        return self.runner.submit(JobRequest(project=project, prompt=prompt, **fields))[0]

    def restart(self) -> None:
        self.runner.close()
        self.runner = Runner(self.store, self.jobs, self.config)
        self.runner.start()

    def wait(self, job_id: str, *states: str, seconds: float = 15):
        """Wait until a job is in one of these states, by default any final one."""
        if not states:
            states = runner.RESUMABLE + ["cancelled"]
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            job = self.jobs.job(job_id)
            if job.state in states:
                return job
            time.sleep(0.02)
        raise AssertionError(f"job is {job.state}: {job.error}")

    def wait_for_event(self, job_id: str, kind: str) -> None:
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if kind in self.kinds(job_id):
                return
            time.sleep(0.02)
        raise AssertionError(f"no {kind} event")

    def kinds(self, job_id: str) -> list[str]:
        result = []
        for event in self.runner.events(job_id):
            result.append(event.kind)
        return result

    def folder(self, job_id: str, number: int = 1) -> Path:
        return paths.attempt_folder(job_id, number)


class TeamWorld(World):
    """The same, with the fake agent in every role of a team."""

    def __init__(self, folder: Path, store, jobs: JobStore, agent: FakeAgent):
        super().__init__(folder, store, jobs, agent)
        self.config.team = dict.fromkeys(self.config.team, "fake")

    def add_other(self, *roles: str) -> FakeAgent:
        """Give these roles to a second agent, "other", which does the same as the fake one."""
        other = FakeAgent(self.agent.control)
        other.name = "other"
        agents_base.register(other)
        for role in roles:
            self.config.team[role] = "other"
        return other

    def attempts(self, parent_id: str, role: str, piece: int | None = None) -> list[tuple]:
        """Return the agent, round and reason of each attempt of an agent."""
        result = []
        for attempt in self.jobs.attempts(self.child(parent_id, role, piece).id):
            result.append((attempt.agent, attempt.round, attempt.reason))
        return result

    def team(self, task: str = "Fix it", **fields):
        """Submit a job that a team does."""
        return self.submit(task, team=True, **fields)

    def child(self, parent_id: str, role: str, piece: int | None = None):
        """Return the job of an agent in the present plan, or None while there is none."""
        for job in self.jobs.children(parent_id):
            if (job.role, job.piece) == (role, piece):
                return job
        return None

    def wait_for_child(self, parent_id: str, role: str, piece: int | None, *states: str):
        """Wait until an agent is there and in one of these states."""
        end = time.monotonic() + 30
        while time.monotonic() < end:
            job = self.child(parent_id, role, piece)
            if job is not None and job.state in states:
                return job
            time.sleep(0.02)
        raise AssertionError(f"no {role} {piece} came to be {states}")

    def launched(self) -> list[tuple]:
        """Return the role, piece, round and reason of each start of the program, in order."""
        result = []
        for launch in self.agent.launches():
            job = self.jobs.job(launch["job"])
            attempt = self.jobs.attempts(job.id)[launch["attempt"] - 1]
            result.append((job.role, job.piece, attempt.round, attempt.reason))
        return result

    def file(self, job, name: str) -> str:
        """Return a file as it is on a job's branch."""
        return git(self.repo, "show", f"{job.branch}:{name}")

    def files(self, job) -> list[str]:
        """Return the names of all files on a job's branch."""
        return git(self.repo, "ls-tree", "-r", "--name-only", job.branch).splitlines()


def without_engine(monkeypatch) -> None:
    """Leave teams alone, so that a test can make their agents by hand."""
    monkeypatch.setattr(Runner, "_look_at_team", lambda runner, job_id: None)
    monkeypatch.setattr(Engine, "is_held", lambda engine, parent: False)


def plan(*after: list[int], titles: tuple[str, ...] = ()) -> dict:
    """Return a script for an orchestrator, with a piece for each list of those it waits for."""
    pieces = []
    for number, others in enumerate(after, start=1):
        title = titles[number - 1] if titles else f"Part {number}"
        pieces.append(
            {
                "title": title,
                "task": f"Do part {number}.",
                "doing": f"doing part {number}",
                "eli5": f"This is part {number}.",
                "files": [],
                "after": others,
            }
        )
    size = "small" if len(pieces) == 1 else "team"
    return {"result": {"size": size, "done_when": ["It works."], "pieces": pieces}}


def problem(piece: int | None, what: str = "It adds wrongly") -> dict:
    return {"piece": piece, "what": what, "eli5": f"Simply: {what}"}


def tried(verdict: str, *problems: dict, commands=("make test",), why: str | None = None) -> dict:
    """Return a script for a tester that names these commands."""
    return {"result": {"verdict": verdict, "commands": list(commands), "problems": list(problems), "why": why}}


def reviewed(verdict: str, *problems: dict, question: str | None = None, recap: str = "It is better now.") -> dict:
    """Return a script for a reviewer."""
    return {"result": {"verdict": verdict, "problems": list(problems), "question": question, "recap": recap}}


def checked(tests: str, verdict: str, *problems: dict, why: str | None = None, **review) -> dict:
    """Return a script for a checker."""
    result = {**tried(tests, *problems, why=why)["result"], **reviewed(verdict, *problems, **review)["result"]}
    return {"result": {**result, "tests": tests}}


def wait_for_file(file: Path) -> None:
    end = time.monotonic() + 10
    while not file.exists():
        assert time.monotonic() < end, f"{file} never appeared"
        time.sleep(0.02)


def kill_supervisor(world, job_id: str, number: int = 1) -> None:
    state = json.loads((world.folder(job_id, number) / "process.json").read_text())
    process = psutil.Process(state["supervisor"]["pid"])
    process.kill()
    end = time.monotonic() + 5
    while processes.is_alive(ProcessRecord(**state["supervisor"])):
        assert time.monotonic() < end
        time.sleep(0.02)
