"""Runs a runner that is killed at a chosen point, as if Retep had lost its power there.

    python crash_at.py <fake agent's folder> <task> <function> <before | after> [value]

The function is named like "retep.jobstore:JobStore.move". It is killed at the first call, or
at the first one that has the value among its arguments. test_runner_crashes uses this.
"""

import importlib
import os
import signal
import sys
import time
from pathlib import Path

from fake_agent import FakeAgent

from retep import paths
from retep.agents import base
from retep.config import Config
from retep.jobstore import JobStore
from retep.models import JobRequest
from retep.runner import Runner
from retep.store import Store


def die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)
    # The system may let this thread run on for a moment.
    time.sleep(20)


def arm(name: str, moment: str, value: str | None) -> None:
    module, path = name.split(":")
    owner = importlib.import_module(module)
    *parents, last = path.split(".")
    for parent in parents:
        owner = getattr(owner, parent)
    original = getattr(owner, last)

    def armed(*args, **kwargs):
        given = [*args, *kwargs.values()]
        if value is not None and value not in given:
            return original(*args, **kwargs)
        if moment == "before":
            die()
        original(*args, **kwargs)
        die()

    setattr(owner, last, armed)


def main() -> None:
    control, task, name, moment, *rest = sys.argv[1:]
    agent = FakeAgent(Path(control))
    base.register(agent)
    arm(name, moment, rest[0] if rest else None)
    store = Store(paths.db_path())
    config = Config(roots=[], exclude=[], default_agent="fake")
    runner = Runner(store, JobStore(paths.db_path()), config)
    runner.start()
    job, _ = runner.submit(JobRequest(project="app", prompt=task))
    if "hang" in task:
        agent.wait_for_launches(1)
        runner.stop(job.id)
    time.sleep(20)


if __name__ == "__main__":
    main()
