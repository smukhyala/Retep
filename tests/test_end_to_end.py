"""The installed `retep` program and a real daemon process, over the real socket.

Everything is real except Codex, which is a script, and one guard: the daemon only
sees processes this test started, so it never looks at the rest of this Mac.
HOME, RETEP_HOME, PATH and the approved root are all temporary.
"""

import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from shutil import copyfile, which

import pytest
from conftest import git, make_repo

from retep import config as settings
from retep.client import Client, RequestFailed
from retep.config import Config

RETEP = Path(sys.executable).parent / "retep"
START_SECONDS = 20
STOP_SECONDS = 20

# Python runs a sitecustomize module at startup. This one limits the process list.
PROCESS_GUARD = """
import os
import psutil

def started_by_the_test(*args, **kwargs):
    test = psutil.Process(int(os.environ["RETEP_TEST_PID"]))
    return iter(test.children(recursive=True))

psutil.process_iter = started_by_the_test
"""

# Codex's answer: one statement citing a real commit fact, and one citing nothing real.
FAKE_CODEX = """
import json
import os
import sys

prompt = sys.stdin.read()
with open(os.environ["RETEP_TEST_PROMPT"], "w") as handle:
    handle.write(prompt)
if os.path.exists(os.environ["RETEP_TEST_PROMPT"] + ".fail"):
    sys.exit(7)
data = prompt.split("<facts>")[-1].split("</facts>")[0]
cited = None
for fact in json.loads(data):
    if fact["kind"] == "git.commit" and fact["project"] == "engine":
        cited = fact["id"]
statements = [
    {"text": "The engine parser is in progress.", "fact_ids": [cited]},
    {"text": "An invented claim.", "fact_ids": ["made-up"]},
]
item = {"type": "agent_message", "text": json.dumps({"statements": statements})}
print(json.dumps({"type": "item.completed", "item": item}))
"""

# Codex doing a job: it notes that it started, and ends once the test lets it.
WORKING_CODEX = """
import json
import os
import sys
import time
from pathlib import Path

prompt = sys.stdin.read()
home = Path(os.environ["HOME"])
with open(home / "starts", "a") as handle:
    handle.write("start\\n")
print(json.dumps({"type": "thread.started", "thread_id": "thread-1"}), flush=True)
Path("parser.py").write_text("done = True\\n")
end = time.monotonic() + 60
while not (home / "go-on").exists() and time.monotonic() < end:
    time.sleep(0.05)
report = {"outcome": "done", "summary": "Half: \\ud800", "requested_profile": None, "reason": None}
item = {"type": "agent_message", "text": json.dumps(report)}
print(json.dumps({"type": "item.completed", "item": item}))
"""


def accept_interrupts() -> None:
    signal.signal(signal.SIGINT, signal.SIG_DFL)


class Machine:
    """A temporary user with projects, a fake Codex and a daemon to start and stop."""

    def __init__(self, base: Path, retep_home: Path):
        self.base = base.resolve()
        self.home = self.base / "user"
        self.root = self.home / "work"
        self.retep_home = retep_home
        self.prompt = self.base / "prompt.txt"
        self.log = self.base / "daemon.log"
        self.daemon = None
        self.agent = None
        self._make_programs()
        self.environment = {
            "HOME": str(self.home),
            "RETEP_HOME": str(retep_home),
            "PATH": str(self.base / "bin"),
            "PYTHONPATH": str(self.base / "guard"),
            "TMPDIR": str(self.base / "tmp"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "COLUMNS": "200",
            "LANG": "en_US.UTF-8",
            "RETEP_TEST_PID": str(os.getpid()),
            "RETEP_TEST_PROMPT": str(self.prompt),
        }

    def _make_programs(self) -> None:
        for name in ["bin", "guard", "tmp", "agents"]:
            (self.base / name).mkdir()
        self.home.mkdir()
        (self.base / "guard" / "sitecustomize.py").write_text(PROCESS_GUARD)
        # PATH holds only these two programs, so a real Codex can never be found.
        codex = self.base / "bin" / "codex"
        codex.write_text(f"#!{sys.executable}\n{FAKE_CODEX}")
        codex.chmod(0o755)
        wrapper = self.base / "bin" / "git"
        wrapper.write_text(f'#!/bin/sh\nexec "{which("git")}" "$@"\n')
        wrapper.chmod(0o755)

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        """Run the installed `retep` program."""
        command = [str(RETEP)]
        command.extend(args)
        return subprocess.run(
            command,
            env=self.environment,
            cwd=self.base,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def json(self, *args: str) -> dict:
        """Run a command with --json and return its answer."""
        result = self.cli(*args, "--json")
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    def start_daemon(self) -> None:
        with self.log.open("w") as log:
            self.daemon = subprocess.Popen(
                [str(RETEP), "daemon", "run"],
                env=self.environment,
                cwd=self.base,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                # A test run in the background ignores Ctrl-C, and would pass that on.
                preexec_fn=accept_interrupts,
            )
        deadline = time.monotonic() + START_SECONDS
        while self.cli("projects").returncode != 0:
            assert self.daemon.poll() is None, self.log.read_text()
            assert time.monotonic() < deadline, self.log.read_text()
            time.sleep(0.1)
        # Without the guard the daemon would look at this Mac's own processes.
        assert "sitecustomize" not in self.log.read_text()

    def stop_daemon(self, number: int = signal.SIGTERM) -> None:
        self.daemon.send_signal(number)
        self.daemon.wait(STOP_SECONDS)

    def start_agent(self, folder: Path) -> None:
        """Run a harmless process whose name is claude."""
        program = self.base / "agents" / "claude"
        # A copy, because macOS names a linked program after the file it points to.
        # Not a copy of /bin/sleep: macOS kills copied system programs.
        copyfile(Path(sys.executable).resolve(), program)
        program.chmod(0o755)
        environment = {
            "PYTHONHOME": sys.base_prefix,
            "DYLD_LIBRARY_PATH": str(Path(sys.base_prefix) / "lib"),
        }
        self.agent = subprocess.Popen(
            [str(program), "-S", "-c", "import time; print('ready', flush=True); time.sleep(120)"],
            cwd=folder,
            env=environment,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self.agent.stdout.readline() == "ready\n"

    def clean_up(self) -> None:
        for process in [self.daemon, self.agent]:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
        if self.agent is not None:
            self.agent.stdout.close()


@pytest.fixture
def machine(tmp_path, short_home):
    """The machine with its projects made and approved, before the daemon starts."""
    made = Machine(tmp_path, short_home)
    root = made.root

    engine = make_repo(root / "engine")
    (engine / "TASKS.md").write_text("# Plan\n\n- [ ] Finish the parser\n")
    (engine / ".env").write_text("PASSWORD=do-not-collect\n")
    git(engine, "worktree", "add", "--quiet", "-b", "side", str(root / "engine-side"))
    git(engine, "worktree", "add", "--quiet", "-b", "third", str(root / "engine-third"))
    (root / "engine-side" / "draft.py").write_text("draft = True\n")

    notes = root / "notes"
    notes.mkdir()
    (notes / "README.md").write_text("# Notes\n")

    # It still looks like a repository, but git cannot read it.
    broken = make_repo(root / "broken")
    (broken / ".git" / "config").write_text("[core\n")

    make_repo(root / "old" / "hidden")

    # No marker: only this session makes the folder a project.
    scratch = root / "scratch"
    scratch.mkdir()
    day = made.home / ".codex" / "sessions" / "2026" / "12" / "21"
    day.mkdir(parents=True)
    session = {"type": "session_meta", "payload": {"cwd": str(scratch)}}
    (day / "rollout.jsonl").write_text(json.dumps(session) + "\n")

    settings.save(Config(roots=[root], exclude=[root / "old"]))
    yield made
    made.clean_up()


@pytest.fixture
def running(machine):
    machine.start_daemon()
    return machine


def snapshot(folder: Path) -> dict:
    """Record the size and change time of everything in a folder."""
    result = {}
    for path in sorted(folder.rglob("*")):
        details = path.lstat()
        result[str(path)] = (details.st_size, details.st_mtime_ns, details.st_mode)
    return result


def project_named(view: dict, name: str) -> dict:
    for project in view["active"]:
        if project["name"] == name:
            return project
    raise AssertionError(f"{name} is not active: {view}")


def values_of(project: dict, kind: str) -> list[dict]:
    values = []
    for fact in project["facts"]:
        if fact["kind"] == kind:
            values.append(fact["value"])
    return values


def test_status_refresh_shows_every_kind_of_project(machine):
    machine.start_agent(machine.root / "engine")
    before = snapshot(machine.home)
    machine.start_daemon()
    result = machine.cli("status", "--refresh")

    assert result.returncode == 0, result.stderr
    output = result.stdout
    assert "facts from just now" in output
    assert output.index("RUNNING") < output.index("ACTIVE PROJECTS") < output.index("PROBLEMS")
    assert "claude · 0 min" in output
    assert "main · 2 uncommitted · last commit just now" in output
    assert "2 worktrees, 2 active, 1 with changes" in output
    assert 'latest commit: "Initial commit"' in output
    assert 'next in TASKS.md: "Finish the parser"' in output
    assert "codex session just now" in output
    assert "notes" in output
    assert "broken: git: " in output.split("PROBLEMS")[1]
    assert "hidden" not in output
    assert "do-not-collect" not in output and ".env" not in output
    # Looking must not change anything the user owns, not even git's index.
    assert snapshot(machine.home) == before


def test_status_json_holds_the_facts(running):
    running.cli("status", "--refresh")
    view = running.json("status")

    names = []
    for project in view["active"]:
        names.append(project["name"])
        assert Path(project["path"]).is_relative_to(running.root)
    assert sorted(names) == ["broken", "engine", "notes", "scratch"]
    assert view["quiet"] == [] and view["missing"] == []
    assert view["refreshed_at"] is not None

    engine = project_named(view, "engine")
    head = values_of(engine, "git.head")[0]
    assert head["branch"] == "main"
    assert head["commit"] == git(running.root / "engine", "rev-parse", "HEAD")
    assert head["worktrees"] == 2
    branches = []
    for worktree in values_of(engine, "git.worktree"):
        branches.append(worktree["branch"])
    assert sorted(branches) == ["side", "third"]
    assert values_of(project_named(view, "scratch"), "session.recent")[0]["agent"] == "codex"
    assert project_named(view, "notes")["kind"] == "folder"

    failed = []
    for error in view["errors"]:
        failed.append((view["project_names"][error["project_id"]], error["collector"]))
    assert failed == [("broken", "git")]
    assert "do-not-collect" not in json.dumps(view)


def test_status_explain_adds_only_cited_statements(running):
    running.cli("status", "--refresh")
    result = running.cli("status", "--explain")

    assert result.returncode == 0, result.stderr
    facts, inferred = result.stdout.split("Inferred")
    assert "ACTIVE PROJECTS" in facts
    assert "The engine parser is in progress." in inferred
    assert "based on: engine git.commit" in inferred
    assert "An invented claim." not in result.stdout
    prompt = running.prompt.read_text()
    assert "Finish the parser" in prompt and "do-not-collect" not in prompt

    Path(str(running.prompt) + ".fail").touch()
    failed = running.cli("status", "--explain")
    assert failed.returncode == 0
    assert "ACTIVE PROJECTS" in failed.stdout
    assert "The summary failed: Codex exited with code 7." in failed.stdout


def test_projects_lists_and_adds(running):
    running.cli("status", "--refresh")
    listed = {}
    for project in running.json("projects")["projects"]:
        listed[project["name"]] = project
    assert sorted(listed) == ["broken", "engine", "notes", "scratch"]
    assert listed["engine"]["checkouts"] == 3

    outside = make_repo(running.base / "outside")
    added = running.cli("projects", "add", "outside")  # relative to the CLI's folder
    assert added.returncode == 0, added.stderr
    assert str(outside) in added.stdout
    assert settings.load().extra == [outside]
    assert project_named(running.json("status"), "outside")["kind"] == "git"

    refused = running.cli("projects", "add", "nowhere")
    assert refused.returncode == 1
    assert len(refused.stderr.splitlines()) == 1 and "is not a folder" in refused.stderr


def test_stopped_daemon_gives_one_line_and_exit_code_3(running):
    running.cli("status", "--refresh")
    identities = {}
    for project in running.json("projects")["projects"]:
        identities[project["name"]] = project["id"]
    socket = running.retep_home / "retep.sock"
    assert stat.S_IMODE(socket.stat().st_mode) == 0o600
    assert stat.S_IMODE(running.retep_home.stat().st_mode) == 0o700

    running.stop_daemon()

    assert running.daemon.returncode == -signal.SIGTERM
    assert not socket.exists()
    for args in [["status"], ["status", "--refresh"], ["projects"], ["projects", "add", "."]]:
        result = running.cli(*args)
        assert result.returncode == 3
        assert result.stdout == ""
        assert result.stderr.splitlines() == [
            "Retep's daemon is not answering. Start it with: retep daemon run"
        ]
    assert "Traceback" not in running.log.read_text()

    # A new daemon still knows the projects by the same IDs.
    running.start_daemon()
    for project in running.json("projects")["projects"]:
        assert project["id"] == identities[project["name"]]


@pytest.mark.parametrize("stop_signal", [signal.SIGTERM, signal.SIGINT])
def test_daemon_stops_promptly_during_a_refresh(machine, stop_signal):
    # More repositories than collector threads, so that work is still queued.
    for number in range(20):
        make_repo(machine.root / f"extra-{number}", commit=False)
    slow = machine.base / "bin" / "git"
    slow.write_text("#!/bin/sh\nexec /bin/sleep 30\n")
    machine.start_daemon()
    assert machine.json("status")["refreshing"] is True

    started = time.monotonic()
    machine.stop_daemon(stop_signal)

    assert time.monotonic() - started < 10
    assert machine.daemon.returncode == -stop_signal
    assert "Traceback" not in machine.log.read_text()
    assert not (machine.retep_home / "retep.sock").exists()


@pytest.mark.parametrize("stop_signal", [signal.SIGTERM, signal.SIGINT])
def test_daemon_stops_promptly_while_a_client_waits(machine, stop_signal):
    # Slow enough to outlast the daemon's patience, in one repository after another.
    slow = machine.base / "bin" / "git"
    slow.write_text("#!/bin/sh\nexec /bin/sleep 30\n")
    for number in range(20):
        make_repo(machine.root / f"extra-{number}", commit=False)
    machine.start_daemon()
    waiting = subprocess.Popen(
        [str(RETEP), "status", "--refresh"],
        env=machine.environment,
        cwd=machine.base,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(1)
    try:
        assert waiting.poll() is None
        started = time.monotonic()
        machine.stop_daemon(stop_signal)
        # launchd would kill it after 20 seconds.
        assert time.monotonic() - started < 17
        assert not (machine.retep_home / "retep.sock").exists()
        assert waiting.wait(5) != 0
    finally:
        waiting.kill()
        waiting.wait()


@pytest.mark.parametrize("stop_signal", [signal.SIGTERM, signal.SIGKILL])
def test_job_outlives_the_daemon_and_is_recorded(machine, stop_signal):
    codex = machine.base / "bin" / "codex"
    codex.write_text(f"#!{sys.executable}\n{WORKING_CODEX}")
    machine.start_daemon()
    machine.cli("status", "--refresh")
    client = Client()
    body = {"project": "engine", "prompt": "Finish the parser", "submission_id": "s1"}
    with pytest.raises(RequestFailed, match="projects allow engine"):
        client.post("/jobs", body)
    command = 'echo prepared > "$HOME/setup"'
    client.post("/projects/allow", {"name": "engine", "setup_command": command})
    job_id = client.post("/jobs", body)["job"]["id"]
    starts = machine.home / "starts"
    try:
        wait_until(starts.exists)
        started = time.monotonic()
        machine.stop_daemon(stop_signal)
        assert time.monotonic() - started < 10
        if stop_signal == signal.SIGTERM:
            assert "Traceback" not in machine.log.read_text()

        machine.start_daemon()
        assert client.get(f"/jobs/{job_id}")["job"]["state"] == "running"
        assert client.post("/jobs", body)["created"] is False
    finally:
        (machine.home / "go-on").touch()
    wait_until(lambda: client.get(f"/jobs/{job_id}")["job"]["state"] != "running")

    # This job's report holds half a character, which must not break the answers.
    job = client.get("/jobs")["jobs"][0]
    assert (job["state"], job["error"]) == ("succeeded", None)
    assert job["changed_files"] == ["parser.py"]
    assert starts.read_text() == "start\n"
    assert (machine.home / "setup").read_text() == "prepared\n"
    kinds = []
    for event in client.get(f"/jobs/{job_id}/events")["events"]:
        kinds.append(event["kind"])
    assert kinds == ["started", "setup", "message", "finished"]
    assert "+done = True" in client.get(f"/jobs/{job_id}/diff")["diff"]
    engine = machine.root / "engine"
    assert git(engine, "show", f"retep/{job_id}:parser.py") == "done = True"
    assert not (engine / "parser.py").exists()
    assert client.post(f"/jobs/{job_id}/stop")["job"]["state"] == "succeeded"
    with pytest.raises(RequestFailed, match="asks for no approval"):
        client.post(f"/jobs/{job_id}/approve")


def wait_until(condition) -> None:
    end = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.05)


def test_relink_shows_the_facts_of_the_new_place(running):
    running.cli("status", "--refresh")
    old = running.root / "engine"
    git(old, "remote", "add", "origin", "https://example.com/me/engine.git")
    running.cli("status", "--refresh")
    identity = ids_by_name(running)["engine"]
    for name in ["engine-side", "engine-third"]:
        git(old, "worktree", "remove", "--force", str(running.root / name))
    new = old.rename(running.root / "motor")
    git(new, "checkout", "--quiet", "-b", "newbranch")
    git(new, "commit", "--quiet", "--allow-empty", "-m", "Second")

    running.environment["COLUMNS"] = "1000"  # so that the long path is not wrapped
    offered = running.cli("status", "--refresh").stdout
    assert f"retep projects relink engine {new}" in offered
    assert running.cli("projects", "relink", "engine", str(new)).returncode == 0

    view = running.json("status")
    assert view["missing"] == []
    motor = project_named(view, "motor")
    assert values_of(motor, "git.head")[0]["branch"] == "newbranch"
    assert values_of(motor, "git.commit")[0]["subject"] == "Second"
    assert ids_by_name(running)["motor"] == identity


def ids_by_name(machine) -> dict:
    """Return each project's ID by its name."""
    result = {}
    for project in machine.json("projects")["projects"]:
        result[project["name"]] = project["id"]
    return result
