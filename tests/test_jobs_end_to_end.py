"""Background jobs with the installed `retep` program, a real daemon and real supervisors.

Only Codex is replaced, by a script that writes down each launch. After every test, no process
that it started may be left.
"""

import json
import signal
import subprocess
import time

import pytest
from conftest import git
from job_machine import machine  # noqa: F401  (a fixture)
from machine import RETEP, wait_until

from retep import processes


def test_run_from_task_to_branch(machine):
    machine.let_agents_finish()
    started = machine.cli("run", "engine", "Write", "alpha", "--solo")
    assert started.returncode == 0, started.stderr
    assert "Starts from: main at " in started.stdout
    assert "uncommitted changes in the main folder (1) are not included" in started.stdout
    job_id = machine.json("jobs")["jobs"][0]["id"]
    assert job_id in started.stdout

    job = machine.wait_for_end(job_id)
    assert (job["state"], job["error"]) == ("succeeded", None)
    assert job["changed_files"] == ["README.md", "alpha.txt"]
    engine = machine.root / "engine"
    assert git(engine, "show", f"retep/{job_id}:alpha.txt") == "alpha"
    assert git(engine, "rev-parse", f"retep/{job_id}~1") == git(engine, "rev-parse", "HEAD")

    shown = machine.cli("jobs", job_id).stdout
    assert "Wrote alpha." in shown and f"retep/{job_id}" in shown
    log = machine.cli("logs", job_id, "--follow").stdout
    assert "add alpha.txt" in log and "succeeded" in log
    assert "thread.started" in machine.cli("logs", job_id, "--raw").stdout
    assert machine.kinds(job_id) == ["started", "file", "file", "message", "finished"]

    launches = machine.launches()
    assert len(launches) == 1
    assert launches[0]["folder"] == job["worktree"]
    assert "Write alpha" in launches[0]["prompt"]
    # The task is private, and other programs can see a command line.
    assert "Write alpha" not in " ".join(launches[0]["arguments"])


def test_an_editing_job_is_done_by_a_team(machine):
    machine.let_agents_finish()
    started = machine.cli("run", "engine", "Write", "alpha", "--agent", "codex")
    assert started.returncode == 0, started.stderr
    assert "A team of agents works on it" in started.stdout
    [listed] = machine.json("jobs")["jobs"]
    job = machine.wait_for_end(listed["id"])
    assert (job["state"], job["ending"], job["error"]) == ("succeeded", "done", None)
    assert git(machine.root / "engine", "show", f"retep/{job['id']}:alpha.txt") == "alpha"
    assert len(machine.launches()) == 3

    seen = machine.cli("watch", job["id"]).stdout
    for text in ("Orchestrator", "Worker", "Checker", "The file is there now.", f"retep review {job['id']}"):
        assert text in seen
    logs = machine.cli("logs", job["id"]).stdout
    worker = logs.split("Worker")[1].split("retep logs ")[1].split()[0]
    assert "add alpha.txt" in machine.cli("logs", worker).stdout
    assert "alpha.txt" in machine.cli("review", job["id"]).stdout


def test_job_survives_closing_the_client_at_once(machine):
    client = subprocess.Popen(
        [str(RETEP), "run", "engine", "Write alpha", "--solo", "--follow", "--json"],
        env=machine.environment,
        cwd=machine.base,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        job_id = json.loads(client.stdout.readline())["job"]["id"]
    finally:
        client.kill()
        client.wait()
        client.stdout.close()

    wait_until(lambda: len(machine.launches()) == 1)
    assert machine.job(job_id)["state"] == "running"
    assert job_id in machine.cli("status").stdout.split("RUNNING")[1]
    machine.let_agents_finish()
    assert machine.wait_for_end(job_id)["state"] == "succeeded"
    assert len(machine.launches()) == 1


@pytest.mark.parametrize("ends_while_away", [True, False])
def test_job_survives_a_killed_daemon(machine, ends_while_away):
    job_id = machine.submit("Write alpha")
    wait_until(lambda: len(machine.launches()) == 1)
    agent = processes.identify(machine.launches()[0]["pid"])

    machine.stop_daemon(signal.SIGKILL)
    assert machine.cli("jobs").returncode == 3
    assert processes.is_alive(agent)
    if ends_while_away:
        machine.let_agents_finish()
        wait_until(lambda: machine.job_processes() == [])
        machine.start_daemon()
    else:
        machine.start_daemon()
        assert machine.job(job_id)["state"] == "running"
        assert processes.is_alive(agent)
        machine.let_agents_finish()

    job = machine.wait_for_end(job_id)
    assert (job["state"], job["error"]) == ("succeeded", None)
    assert job["changed_files"] == ["README.md", "alpha.txt"]
    # Nothing was started again, and no event is missing or repeated.
    assert len(machine.launches()) == 1
    assert machine.kinds(job_id) == ["started", "file", "file", "message", "finished"]


@pytest.mark.parametrize("daemon_restarted", [False, True])
def test_stop_leaves_no_process(machine, daemon_restarted):
    job_id = machine.submit("Leave programs behind")
    wait_until(lambda: len(machine.launches()) == 1)
    if daemon_restarted:
        machine.stop_daemon(signal.SIGKILL)
        machine.start_daemon()
    records = []
    for pid in sorted(machine.recorded()):
        records.append(processes.identify(pid))
    assert len(records) == 4  # supervisor, agent and two programs in sessions of their own
    for record in records:
        assert processes.is_alive(record)
    # The check for leftovers after each test sees all of them.
    def sees_exactly_these():
        seen = set()
        for process in machine.job_processes():
            seen.add(process.pid)
        return seen == machine.recorded()

    # Waiting, because a daemon that has just started runs git, which comes and goes.
    wait_until(sees_exactly_these)

    stopped = machine.cli("stop", job_id)

    assert stopped.returncode == 0, stopped.stderr
    assert "cancelled" in stopped.stdout
    # At once, without waiting: the command answers when everything is gone.
    for record in records:
        assert not processes.is_alive(record)
    assert machine.job_processes() == []
    job = machine.job(job_id)
    assert (job["state"], job["changed_files"]) == ("cancelled", ["half.txt"])
    time.sleep(1)
    assert len(machine.launches()) == 1


def test_approval_grants_one_attempt(machine):
    job_id = machine.submit("Fetch the page")
    job = machine.wait_for_end(job_id)
    assert job["state"] == "needs_approval"
    assert job_id in machine.cli("status").stdout.split("NEEDS YOU")[1]

    # Without a terminal, or with a stray key, nothing is granted.
    assert machine.cli("approve", job_id).returncode == 1
    assert "Nothing was changed" in machine.cli_with_terminal("y", "approve", job_id).stdout
    assert machine.job(job_id)["state"] == "needs_approval"
    assert len(machine.launches()) == 1

    approved = machine.cli_with_terminal("approve", "approve", job_id)
    assert approved.returncode == 0, approved.stderr
    assert "Asks for: edit+network (the job has edit)" in approved.stdout
    assert "The page is online." in approved.stdout
    job = machine.wait_for_end(job_id)
    assert (job["state"], job["profile"]) == ("succeeded", "edit")
    assert job["changed_files"] == ["page.txt", "plan.txt"]

    first, second = machine.launches()
    assert "permissions.retep.network.enabled=false" in first["arguments"]
    assert "permissions.retep.network.enabled=true" in second["arguments"]
    assert second["arguments"][-3:] == ["resume", f"thread-{first['pid']}", "-"]
    assert second["folder"] == first["folder"]

    # The next attempt is back to what the job was given.
    machine.let_agents_finish()
    assert machine.cli("resume", job_id, "Write beta").returncode == 0
    assert machine.wait_for_end(job_id)["state"] == "succeeded"
    third = machine.launches()[2]
    assert "permissions.retep.network.enabled=false" in third["arguments"]
    assert third["arguments"][-3:] == ["resume", f"thread-{first['pid']}", "-"]


def test_refused_approval_keeps_the_work(machine):
    job_id = machine.submit("Fetch the page")
    assert machine.wait_for_end(job_id)["state"] == "needs_approval"
    refused = machine.cli_with_terminal("refuse", "approve", job_id)
    assert refused.returncode == 0, refused.stderr
    assert machine.job(job_id)["state"] == "failed"
    assert git(machine.root / "engine", "show", f"retep/{job_id}:plan.txt") == "fetch it"
    assert len(machine.launches()) == 1


def test_two_jobs_in_one_repository_stay_apart(machine):
    names = {}
    for name in ["alpha", "beta"]:
        names[machine.submit(f"Write {name}")] = name
    wait_until(lambda: len(machine.launches()) == 2)
    folders = set()
    for job_id in names:
        job = machine.job(job_id)
        assert job["state"] == "running"
        folders.add(job["worktree"])
    assert len(folders) == 2
    # A third waits for a free place.
    waiting = machine.submit("Write gamma")
    time.sleep(1)
    assert machine.job(waiting)["state"] == "queued"
    assert len(machine.launches()) == 2

    machine.let_agents_finish()
    names[waiting] = "gamma"
    engine = machine.root / "engine"
    for job_id, name in names.items():
        job = machine.wait_for_end(job_id)
        assert job["state"] == "succeeded"
        assert job["changed_files"] == ["README.md", f"{name}.txt"]
        assert git(engine, "show", f"retep/{job_id}:README.md") == f"Changed for {name}"
    assert len(machine.launches()) == 3
