"""Background jobs with the installed `retep` program, a real daemon and real supervisors.

Only Codex is replaced, by a script that writes down each launch. After every test, no process
that it started may be left.
"""

import json
import signal
import subprocess
import sys
import time

import psutil
import pytest
from conftest import git, make_repo
from machine import RETEP, Machine, wait_until

from retep import config as settings
from retep import processes
from retep.config import Config

# What it does depends on the task. Each launch is a line in ~/launches, and each program
# it leaves behind a line in ~/left.
JOB_CODEX = """
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

home = Path(os.environ["HOME"])
arguments = sys.argv[1:]
prompt = sys.stdin.read()


def say(**values):
    print(json.dumps(values), flush=True)


def note(name, value):
    with open(home / name, "a") as handle:
        handle.write(json.dumps(value) + "\\n")


def write(name, text):
    Path(name).write_text(text)
    change = {"path": name, "kind": "add"}
    say(type="item.completed", item={"type": "file_change", "changes": [change]})


def finish(outcome, summary, profile=None, reason=None):
    report = {
        "outcome": outcome,
        "summary": summary,
        "requested_profile": profile,
        "reason": reason,
    }
    say(type="item.completed", item={"type": "agent_message", "text": json.dumps(report)})
    sys.exit(0)


launch = {"pid": os.getpid(), "folder": os.getcwd(), "arguments": arguments, "prompt": prompt}
if "resume" not in arguments:
    say(type="thread.started", thread_id=f"thread-{os.getpid()}")

if "Leave programs" in prompt:
    stubborn = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "print('ready', flush=True); time.sleep(120)"
    )
    # One is a child in its own session. The other's parent ends at once.
    child = subprocess.Popen(
        [sys.executable, "-c", stubborn], start_new_session=True, stdout=subprocess.PIPE
    )
    child.stdout.readline()
    note("left", child.pid)
    starter = (
        "import subprocess, sys;"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],"
        " start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL);"
        "print(p.pid)"
    )
    done = subprocess.run([sys.executable, "-c", starter], capture_output=True, text=True)
    note("left", int(done.stdout))
    write("half.txt", "half")
    note("launches", launch)
    time.sleep(120)

note("launches", launch)
if "Fetch the page" in prompt or "Your request was approved" in prompt:
    if "permissions.retep.network.enabled=true" not in arguments:
        write("plan.txt", "fetch it")
        finish("needs_approval", "Planned the fetch.", "edit+network", "The page is online.")
    write("page.txt", "fetched")
    finish("done", "Fetched the page.")

name = re.findall(r"Write (\\w+)", prompt)[-1]
write(name + ".txt", name)
write("README.md", "Changed for " + name)
end = time.monotonic() + 60
while not (home / "go-on").exists() and time.monotonic() < end:
    time.sleep(0.05)
finish("done", f"Wrote {name}.")
"""


class JobMachine(Machine):
    """A machine whose Codex does jobs, with an allowed repository "engine"."""

    def launches(self) -> list[dict]:
        return self._lines("launches")

    def left_programs(self) -> list[int]:
        return self._lines("left")

    def _lines(self, name: str) -> list:
        file = self.home / name
        result = []
        if file.exists():
            for line in file.read_text().splitlines():
                result.append(json.loads(line))
        return result

    def let_agents_finish(self) -> None:
        (self.home / "go-on").touch()

    def submit(self, task: str) -> str:
        return self.json("run", "engine", task)["job"]["id"]

    def job(self, job_id: str) -> dict:
        return self.json("jobs", job_id)["job"]

    def wait_for_end(self, job_id: str) -> dict:
        wait_until(lambda: self.job(job_id)["state"] not in ["queued", "running"])
        return self.job(job_id)

    def kinds(self, job_id: str) -> list[str]:
        result = []
        for event in self.json("logs", job_id)["events"]:
            result.append(event["kind"])
        return result

    def job_processes(self) -> list[psutil.Process]:
        """Return this machine's processes, without the daemon and the git it runs for itself."""
        ignored = {self.daemon.pid}
        try:
            for child in psutil.Process(self.daemon.pid).children(recursive=True):
                if not self._is_of_a_job(child):
                    ignored.add(child.pid)
        except psutil.NoSuchProcess:
            pass
        found = []
        for process in self.processes():
            if process.pid not in ignored:
                found.append(process)
        return found

    def _is_of_a_job(self, process: psutil.Process) -> bool:
        try:
            return "retep.supervisor" in process.cmdline() or process.pid in self.recorded()
        except psutil.Error:
            return False

    def recorded(self) -> set[int]:
        """Return the IDs of all supervisors, agents and left programs that were written down."""
        found = set(self.left_programs())
        for launch in self.launches():
            found.add(launch["pid"])
        for file in self.retep_home.glob("jobs/*/attempts/*/process.json"):
            found.add(json.loads(file.read_text())["supervisor"]["pid"])
        return found


@pytest.fixture
def machine(tmp_path, short_home):
    """The machine with its daemon running. Afterwards, nothing it started may be left."""
    made = JobMachine(tmp_path, short_home)
    codex = made.base / "bin" / "codex"
    codex.write_text(f"#!{sys.executable}\n{JOB_CODEX}")
    engine = make_repo(made.root / "engine")
    (engine / "README.md").write_text("Not committed\n")
    settings.save(Config(roots=[made.root], exclude=[]))
    before = git_state(engine)
    try:
        made.start_daemon()
        assert made.cli("status", "--refresh").returncode == 0
        refused = made.cli("run", "engine", "Write nothing")
        assert refused.returncode == 1 and "projects allow engine" in refused.stderr
        allowed = made.cli_with_terminal("y", "projects", "allow", "engine")
        assert allowed.returncode == 0, allowed.stderr
        yield made
        # The daemon still runs, so nothing but the jobs' own supervisors ended them.
        wait_until(lambda: made.job_processes() == [])
        made.stop_daemon()
        wait_until(lambda: made.processes() == [])
        for pid in made.recorded():
            assert not psutil.pid_exists(pid)
        assert "Traceback" not in made.log.read_text()
        # Jobs never touch the main folder, its index or its branch.
        assert git_state(engine) == before
    finally:
        made.clean_up()
        for process in made.processes():
            process.kill()


def git_state(repo) -> tuple:
    index = (repo / ".git" / "index").read_bytes()
    files = {}
    for path in repo.iterdir():
        if path.is_file():
            files[path.name] = path.read_text()
    return git(repo, "symbolic-ref", "HEAD"), git(repo, "rev-parse", "HEAD"), index, files


def test_run_from_task_to_branch(machine):
    machine.let_agents_finish()
    started = machine.cli("run", "engine", "Write", "alpha")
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


def test_job_survives_closing_the_client_at_once(machine):
    client = subprocess.Popen(
        [str(RETEP), "run", "engine", "Write alpha", "--follow", "--json"],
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
    seen = set()
    for process in machine.job_processes():
        seen.add(process.pid)
    assert seen == machine.recorded()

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
