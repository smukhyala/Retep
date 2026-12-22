"""A machine for tests of the runner: projects, stores, the fake agent and a runner."""

import json
import time
from pathlib import Path

import psutil
from conftest import make_repo
from fake_agent import FakeAgent

from retep import paths, processes, runner
from retep.config import Config
from retep.jobstore import JobStore
from retep.models import Checkout, FoundProject, JobRequest
from retep.processes import ProcessRecord
from retep.runner import Runner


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


def wait_for_file(file: Path) -> None:
    end = time.monotonic() + 10
    while not file.exists():
        assert time.monotonic() < end, f"{file} never appeared"
        time.sleep(0.02)


def kill_supervisor(world, job_id: str) -> None:
    state = json.loads((world.folder(job_id) / "process.json").read_text())
    process = psutil.Process(state["supervisor"]["pid"])
    process.kill()
    end = time.monotonic() + 5
    while processes.is_alive(ProcessRecord(**state["supervisor"])):
        assert time.monotonic() < end
        time.sleep(0.02)
