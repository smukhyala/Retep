"""Runs a runner that is killed at a chosen point, as if Retep had lost its power there.

    python crash_at.py <fake agent's folder> <task> <function> <before | after> [value]

A task with "hang" and no limit is stopped as soon as its agent runs. One that begins with "Team:"
is done by a team, with the fake agent in every role. "other worker" in it gives the workers to a
second one, and "within 40 tokens" sets a limit. "Then:<job ID>:<message>" resumes a job that has
ended instead, and approves it without a message. "Refuse:<job ID>:" and "Again:<job
ID>:<message>" refuse and resume one.

The function is named like "retep.jobstore:JobStore.move". It is killed at the first call, or
at the first one that has the value among its arguments. "*x" stands for any text that ends in x.
test_runner_crashes and test_team_crashes use this.
"""

import importlib
import os
import re
import signal
import sys
import time
from pathlib import Path

from fake_agent import FakeAgent

from retep import paths
from retep import runner as runner_module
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


def is_among(value: str, given: list) -> bool:
    if not value.startswith("*"):
        return value in given
    for argument in given:
        if type(argument) is str and argument.endswith(value[1:]):
            return True
    return False


def arm(name: str, moment: str, value: str | None) -> None:
    module, path = name.split(":")
    owner = importlib.import_module(module)
    *parents, last = path.split(".")
    for parent in parents:
        owner = getattr(owner, parent)
    original = getattr(owner, last)

    def armed(*args, **kwargs):
        given = [*args, *kwargs.values()]
        if value is not None and not is_among(value, given):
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
    other = FakeAgent(Path(control))
    other.name = "other"
    base.register(other)
    arm(name, moment, rest[0] if rest else None)
    runner_module.TOKEN_SECONDS = 0.0  # Count at each look, so that a limit is reached soon.
    store = Store(paths.db_path())
    config = Config(roots=[], exclude=[], default_agent="fake")
    config.team = dict.fromkeys(config.team, "fake")
    if "other worker" in task:
        config.team["worker"] = "other"
    runner = Runner(store, JobStore(paths.db_path()), config)
    runner.start()
    if task.startswith("Then:"):
        _, job_id, message = task.split(":", 2)
        if message:
            runner.resume(job_id, message)
        else:
            runner.approve(job_id)
        time.sleep(30)
        return
    if task.startswith(("Refuse:", "Again:")):
        command, job_id, message = task.split(":", 2)
        if command == "Refuse":
            runner.refuse(job_id)
        else:
            runner.resume(job_id, message or None)
        time.sleep(30)
        return
    limit = re.search(r"within (\d+) tokens", task)
    token_limit = None if limit is None else int(limit[1])
    request = JobRequest(project="app", prompt=task, team=task.startswith("Team:"), token_limit=token_limit)
    job, _ = runner.submit(request)
    if "hang" in task and token_limit is None:
        agent.wait_for_launches(1)
        runner.stop(job.id)
    time.sleep(30)


if __name__ == "__main__":
    main()
