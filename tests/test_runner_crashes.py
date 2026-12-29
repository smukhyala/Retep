"""Retep is killed at each step of a job, and a new runner takes over. Only the agent is fake."""

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import git
from job_world import World, wait_for_file

from retep import gitio, paths

SCRIPT = Path(__file__).with_name("crash_at.py")
KINDS = [
    "started",
    "setup_started",
    "setup",
    "message",
    "command",
    "file",
    "usage",
    "finished",
]

# No attempt is on record yet, or its supervisor lives on. The job goes on by itself.
CONTINUES = [
    ("retep.jobstore:JobStore.submit", "after"),
    ("retep.isolation:create", "before"),
    ("retep.isolation:_settle", "before"),
    ("retep.isolation:create", "after"),
    ("retep.jobstore:JobStore.update_job", "after"),
    ("retep.jobstore:JobStore.add_attempt", "before"),
    ("retep.processes:start_supervisor", "after"),
    ("retep.jobstore:JobStore.update_attempt", "after", "running"),
    ("retep.runner:Runner._finish", "before"),
    ("retep.isolation:commit", "before"),
    ("retep.isolation:commit", "after"),
    ("retep.isolation:write_diff", "after"),
    ("retep.runner:Runner._note_finish", "before"),
    ("retep.runner:Runner._note_finish", "after"),
    ("retep.jobstore:JobStore.update_attempt", "after", "finished"),
    ("retep.jobstore:JobStore.move", "after", "succeeded"),
]
# The attempt is on record, and nothing proves that its agent did not start.
INTERRUPTED = [
    ("retep.jobstore:JobStore.add_attempt", "after"),
    ("fake_agent:FakeAgent.launch", "before"),
    ("retep.processes:start_supervisor", "before"),
    ("retep.processes:write_json", "before"),
    ("retep.processes:write_json", "after"),
]


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent):
    made = World(tmp_path, store, jobs, fake_agent)
    jobs.allow(made.ids["app"], f"echo ran >> '{fake_agent.control / 'setups'}'")
    yield made
    made.runner.close()


def crashing(world, task: str, point: tuple) -> tuple[list[str], dict[str, str]]:
    """Return the command and environment of a Retep that submits a job and is killed there."""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(SCRIPT.parent)
    return [sys.executable, str(SCRIPT), str(world.agent.control), task, *point], environment


def crash(world, task: str, point: tuple) -> str:
    """Submit a job to a Retep that is killed at the point. Return the job's ID."""
    command, environment = crashing(world, task, point)
    result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=40)
    assert result.returncode == -signal.SIGKILL, result.stderr
    found = world.jobs.jobs()
    assert len(found) == 1
    return found[0].id


def setups(world) -> int:
    file = world.agent.control / "setups"
    if not file.exists():
        return 0
    return len(file.read_text().splitlines())


@pytest.mark.parametrize("point", CONTINUES, ids=" ".join)
def test_job_goes_on_after_a_crash_and_runs_once(world, point):
    job_id = crash(world, "fake:edit", point)
    world.runner.start()
    done = world.wait(job_id)
    assert (done.state, done.error, done.note) == ("succeeded", None, None)
    assert len(world.agent.launches()) == 1
    assert setups(world) == 1
    attempts = world.jobs.attempts(job_id)
    assert len(attempts) == 1
    assert attempts[0].state == "finished"
    assert world.kinds(job_id) == KINDS
    assert done.report.outcome == "done"
    assert done.changed_files == ["fake.txt"]
    assert (paths.job_folder(job_id) / "diff.patch").read_text().count("+fake work") == 1
    commits = git(world.repo, "rev-list", "--count", f"{done.base_commit}..{done.branch}")
    assert commits == "1"
    assert git(world.repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("point", INTERRUPTED, ids=" ".join)
def test_crash_around_the_launch_interrupts_and_never_runs_again(world, point):
    job_id = crash(world, "fake:edit", point)
    world.runner.start()
    # A supervisor that was recorded, but not yet told to begin, first has to end.
    world.wait(job_id, "interrupted")
    assert world.jobs.attempts(job_id)[0].state == "finished"
    assert world.agent.launches() == []
    assert setups(world) == 0
    # The person can still go on with it.
    world.runner.resume(job_id, None)
    assert world.wait(job_id).state == "succeeded"
    assert len(world.agent.launches()) == 1


@pytest.mark.parametrize("moment", ["before", "after"])
def test_crash_while_stopping_still_cancels(world, moment):
    job_id = crash(world, "fake:hang", ("retep.attemptfiles:end_processes", moment))
    world.runner.start()
    assert world.jobs.job(job_id).state == "cancelled"
    assert world.agent.running() == []
    assert world.kinds(job_id).count("finished") == 1


def test_job_succeeds_after_a_crash_that_a_slow_checkout_outlived(world, tmp_path):
    names = []
    for number in range(8):
        names.append(f"f{number}.big")
        (world.repo / names[-1]).write_text(f"{number}\n")
    (world.repo / ".gitattributes").write_text("*.big filter=slow\n")
    git(world.repo, "add", ".")
    git(world.repo, "commit", "--quiet", "-m", "Add large files")
    begun = tmp_path / "begun"
    git(world.repo, "config", "filter.slow.smudge", f"touch '{begun}'; sleep 0.4; cat")
    command, environment = crashing(world, "fake:edit", ("retep.isolation:_settle", "before"))
    # launchd kills the whole process group of a daemon.
    daemon = subprocess.Popen(command, env=environment, start_new_session=True)
    try:
        wait_for_file(begun)
    finally:
        os.killpg(daemon.pid, signal.SIGKILL)
        daemon.wait(10)
    job_id = world.jobs.jobs()[0].id
    (copy,) = Path(paths.worktree_places(job_id)).parent.iterdir()
    assert gitio.running_git(copy, copy) is not None
    world.runner.start()
    done = world.wait(job_id, seconds=30)
    assert (done.state, done.error) == ("succeeded", None)
    assert done.changed_files == ["fake.txt"]
    for name in names:
        assert (done.worktree / name).exists()
    assert gitio.running_git(copy, copy) is None
    assert len(world.agent.launches()) == 1


def test_a_crash_while_work_waits_to_be_saved_loses_neither_that_nor_the_report(world):
    lock = '"$(git rev-parse --absolute-git-dir)/index.lock"'
    # No git makes a folder of that name, so nothing clears it away.
    world.jobs.allow(world.ids["app"], f"mkdir {lock}")
    job_id = crash(world, "fake:edit", ("retep.runner:Runner._put_off", "after"))
    job = world.jobs.job(job_id)
    assert (job.state, job.report) == ("running", None)
    (job.git_dir / "index.lock").rmdir()
    world.runner.start()
    done = world.wait(job_id)
    assert (done.state, done.changed_files, done.note) == ("succeeded", ["fake.txt"], None)
    assert done.report.summary == "Edited fake.txt."
    assert len(world.agent.launches()) == 1 and world.kinds(job_id).count("finished") == 1
