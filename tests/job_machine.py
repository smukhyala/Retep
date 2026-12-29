"""A Machine whose Codex does jobs, for the end-to-end tests of jobs and of phone access.

Import the fixture `machine`. After every test, no process that it started may be left.
"""

import json
import sys

import psutil
import pytest
from conftest import git, make_repo
from machine import Machine, wait_until

from retep import config as settings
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
if arguments == ["app-server"]:
    sys.exit()  # It is asked about the plan, and does no job.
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


def finish(outcome, summary, profile=None, reason=None, result=None):
    report = {
        "outcome": outcome,
        "summary": summary,
        "requested_profile": profile,
        "reason": reason,
    }
    if result is not None:
        report.update(did="Did it", eli5=summary, decisions=[], result=result)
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
asked = {}
for argument in arguments:
    if argument.endswith("schema.json"):
        asked = json.loads(Path(argument).read_text())["properties"].get("result", {}).get("properties", {})
if "pieces" in asked:
    piece = {"title": "The file", "task": "Do all of it.", "doing": "writing the file", "eli5": "It is a file.",
             "files": [], "after": []}
    finish("done", "Planned it.", result={"size": "small", "done_when": ["It is there."], "pieces": [piece]})
if "tests" in asked:
    ran = {"type": "command_execution", "command": "make test", "exit_code": 0, "aggregated_output": "ok"}
    say(type="item.completed", item=ran)
    result = {"tests": "pass", "commands": ["make test"], "problems": [], "why": None, "verdict": "approve",
              "question": None, "recap": "The file is there now."}
    finish("done", "Checked it.", result=result)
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
        return self.json("run", "engine", task, "--solo")["job"]["id"]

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
