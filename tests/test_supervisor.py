"""The supervisor as its own program, with small scripts as setup commands and agents."""

import json
import os
import signal
import subprocess
import sys
import time

import psutil
import pytest
from conftest import git, make_project, make_repo

from retep import attemptfiles, isolation, processes
from retep.agents.base import LaunchRequest
from retep.attemptfiles import STOP_SECONDS
from retep.processes import (
    ProcessRecord,
    is_alive,
    start_supervisor,
    stop_leftovers,
    stop_tree,
)

SECONDS = 20


class Attempt:
    """One attempt folder and what happens in it."""

    def __init__(self, folder, workspace, agent):
        self.folder = folder
        self.workspace = workspace
        self.agent = agent
        self.records = []

    def prepare(self, word="edit", setup=None, command=None):
        """Write what the runner writes. setup is Python code, command replaces the agent's."""
        (self.folder / "prompt.txt").write_text(f"The prompt. fake:{word}")
        request = LaunchRequest(
            workspace=self.workspace,
            temporary=self.folder,
            common_dir=None,
            profile="edit",
            schema=self.folder / "schema.json",
            session_id=None,
            denied=[],
            mark=self.folder / processes.SANDBOX_MARK,
        )
        launch = self.agent.launch(request)
        environment = launch.environment
        environment["MARK"] = "agent"
        first = None
        if setup is not None:
            first = {
                "command": [sys.executable, "-c", setup],
                "environment": {"PATH": os.environ["PATH"], "MARK": "setup"},
            }
        data = {
            "setup": first,
            "agent": {"command": command or launch.command, "environment": environment},
            "folder": str(self.workspace),
        }
        (self.folder / "launch.json").write_text(json.dumps(data))

    def start(self):
        record = start_supervisor(self.folder)
        self.records.append(record)
        return record

    def process(self):
        """Return process.json, with records in place of dicts."""
        data = json.loads((self.folder / "process.json").read_text())
        for name in ("supervisor", "agent"):
            if data[name] is not None:
                data[name] = ProcessRecord(**data[name])
                self.records.append(data[name])
        return data

    def result(self):
        file = self.folder / "result.json"
        wait_until(file.exists)
        return json.loads(file.read_text())


def wait_until(condition, seconds=SECONDS):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)


@pytest.fixture
def attempt(tmp_path, fake_agent):
    folder = tmp_path / "attempt"
    folder.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    created = Attempt(folder, workspace, fake_agent)
    yield created
    if (folder / "process.json").exists():
        created.process()
    for record in created.records:
        stop_tree(record, 0)


def test_setup_then_agent_then_result(attempt):
    setup = "import os; print(os.environ['MARK']); print(os.getcwd()); open('made', 'w').close()"
    attempt.prepare(setup=setup)
    began = time.time()
    supervisor = attempt.start()

    result = attempt.result()
    assert began <= result.pop("finished_at") <= time.time()
    assert result == {"stage": "agent", "exit_code": 0, "stopped": False, "error": None}
    lines = (attempt.folder / "setup.log").read_text().splitlines()
    assert lines == ["setup", str(attempt.workspace.resolve())]
    assert (attempt.workspace / "made").exists()
    launch = attempt.agent.launches()[0]
    assert launch["environment"]["MARK"] == "agent"
    assert launch["folder"] == str(attempt.workspace.resolve())
    assert attempt.agent.report(attempt.folder / "output.jsonl").outcome == "done"
    process = attempt.process()
    assert process["stage"] == "agent"
    assert process["supervisor"] == supervisor
    assert process["agent"].pid == launch["pid"]


def test_a_failed_setup_is_told_to_the_agent_which_goes_on(attempt):
    attempt.prepare(setup="import sys; print('no network', file=sys.stderr); sys.exit(4)")
    attempt.start()
    result = attempt.result()
    assert (result["stage"], result["exit_code"]) == ("agent", 0)
    assert (result["stopped"], result["error"]) == (False, None)
    assert (attempt.folder / "setup.log").read_text() == "no network\n"
    ended = json.loads((attempt.folder / "setup.json").read_text())
    assert ended == {"exit_code": 4, "error": None}
    assert attempt.agent.launches()[0]["prompt"] == (
        "The prompt. fake:edit\n\n"
        "The setup command failed, so installed packages may be missing: no network\n"
        "You have no way to repair that from here. Do what can be done without it.\n"
        "Do not say that something was tested if it could not be. Name in your report what could"
        " not be checked."
    )


def test_a_setup_that_cannot_start_is_told_too(attempt):
    attempt.prepare(setup="pass")
    file = attempt.folder / "launch.json"
    launch = json.loads(file.read_text())
    launch["setup"]["command"] = ["/nowhere/setup"]
    file.write_text(json.dumps(launch))
    attempt.start()
    assert attempt.result()["stage"] == "agent"
    ended = json.loads((attempt.folder / "setup.json").read_text())
    assert ended["exit_code"] is None
    assert "/nowhere/setup" in ended["error"]
    assert "missing: The setup command could not start" in attempt.agent.launches()[0]["prompt"]


def test_a_setup_that_succeeds_adds_nothing_to_the_prompt(attempt):
    attempt.prepare(setup="pass")
    attempt.start()
    attempt.result()
    ended = json.loads((attempt.folder / "setup.json").read_text())
    assert ended == {"exit_code": 0, "error": None}
    assert attempt.agent.launches()[0]["prompt"] == "The prompt. fake:edit"


@pytest.mark.parametrize("moment", ["_run_program", "setup_failure"])
def test_a_stop_just_as_setup_fails_starts_no_agent(attempt, moment):
    """The stop arrives right as setup ends, or once its failure has been written down."""
    attempt.prepare(setup="import sys; sys.exit(4)")
    code = f"""
import os, signal, sys
from pathlib import Path
from retep import attemptfiles, supervisor

module = supervisor if {moment!r} == "_run_program" else attemptfiles
original = getattr(module, {moment!r})

def then_stop(*arguments):
    value = original(*arguments)
    os.kill(os.getpid(), signal.SIGTERM)
    return value

setattr(module, {moment!r}, then_stop)
supervisor.run(Path(sys.argv[1]))
"""
    command = [sys.executable, "-c", code, str(attempt.folder)]
    subprocess.run(command, timeout=SECONDS, check=True)
    result = attempt.result()
    assert (result["stage"], result["stopped"]) == ("setup", True)
    assert attempt.agent.launches() == []


def test_a_stop_during_setup_does_not_wait_for_its_log_to_be_read(attempt):
    attempt.prepare(setup="import sys; print('a large log'); sys.exit(4)")
    code = """
import os, signal, sys
from pathlib import Path
from retep import attemptfiles, supervisor

original = supervisor._run_program

def then_stop(*arguments):
    value = original(*arguments)
    os.kill(os.getpid(), signal.SIGTERM)
    return value

def read(output):
    (output.parent / "log-was-read").touch()

supervisor._run_program = then_stop
attemptfiles.cause = read
supervisor.run(Path(sys.argv[1]))
"""
    subprocess.run([sys.executable, "-c", code, str(attempt.folder)], timeout=SECONDS, check=True)
    result = attempt.result()
    assert (result["stage"], result["stopped"]) == ("setup", True)
    assert not (attempt.folder / "log-was-read").exists()


def start_at(attempt, tmp_path):
    """Let the attempt be one of a team, whose work removes README.md. Return its workspace and the commit."""
    repo = make_repo(tmp_path / "app")
    workspace = isolation.create(make_project(repo), "7f3a01", None)
    commit = git(repo, "commit-tree", git(repo, "hash-object", "-w", "-t", "tree", "/dev/null"), "-p", "HEAD", "-m", "Team")
    attempt.workspace = workspace.path
    return workspace, commit


def prepare_child(attempt, workspace, commit, **more):
    attempt.prepare(**more)
    file = attempt.folder / "launch.json"
    launch = json.loads(file.read_text())
    launch["start_at"] = {"workspace": isolation.as_text(workspace), "commit": commit}
    file.write_text(json.dumps(launch))


@pytest.mark.parametrize("trouble", ["another commit", "a changed file"])
def test_setup_runs_only_where_it_is_allowed(attempt, tmp_path, trouble):
    workspace, commit = start_at(attempt, tmp_path)
    if trouble == "another commit":
        isolation.bring_to(workspace, commit)
    else:
        (workspace.path / "README.md").write_text("changed\n")
    prepare_child(attempt, workspace, commit, setup="open('made', 'w').close()")
    attempt.start()
    result = attempt.result()
    assert (result["stage"], result["exit_code"], result["stopped"]) == ("setup", None, False)
    assert result["error"].startswith("No agent was started: ")
    assert str(workspace.path) in result["error"]
    assert not (workspace.path / "made").exists()
    assert not (attempt.folder / "setup.log").exists()
    assert attempt.agent.launches() == []


@pytest.mark.parametrize("setup", ["pass", None])
def test_a_stop_before_the_teams_work_is_there_is_setups(attempt, tmp_path, setup):
    """With or without a setup command, no agent has worked, and the copy stays where it was."""
    workspace, commit = start_at(attempt, tmp_path)
    prepare_child(attempt, workspace, commit, setup=setup)
    supervisor = supervise_with(
        attempt,
        """
bring = supervisor._bring
def after_a_stop(*args):
    os.kill(os.getpid(), 15)
    return bring(*args)
supervisor._bring = after_a_stop
""",
    )
    assert supervisor.wait(SECONDS) == 0
    result = attempt.result()
    assert (result["stage"], result["stopped"], result["error"]) == ("setup", True, None)
    assert isolation.tip(workspace) == workspace.base_commit
    assert attempt.agent.launches() == []


@pytest.mark.parametrize("setup", ["pass", None])
def test_a_stop_once_the_teams_work_is_there_is_setups_too(attempt, tmp_path, setup):
    workspace, commit = start_at(attempt, tmp_path)
    prepare_child(attempt, workspace, commit, setup=setup)
    supervisor = supervise_with(
        attempt,
        """
bring = supervisor._bring
def then_stop(*args):
    value = bring(*args)
    os.kill(os.getpid(), 15)
    return value
supervisor._bring = then_stop
""",
    )
    assert supervisor.wait(SECONDS) == 0
    result = attempt.result()
    assert (result["stage"], result["stopped"]) == ("setup", True)
    assert isolation.tip(workspace) == commit
    assert attempt.agent.launches() == []


def test_prompt_reaches_stdin_and_not_the_arguments(attempt):
    attempt.prepare("wait")
    attempt.start()
    launch = attempt.agent.wait_for_launches(1)[0]
    assert launch["prompt"] == "The prompt. fake:wait"
    for argument in psutil.Process(launch["pid"]).cmdline():
        assert "The prompt" not in argument
    attempt.agent.release()
    assert attempt.result()["exit_code"] == 0


def test_agent_errors_are_kept_with_its_exit_code(attempt):
    attempt.prepare("crash")
    attempt.start()
    assert attempt.result()["exit_code"] == 3
    assert "fake crash" in (attempt.folder / "errors.log").read_text()


def test_supervisor_outlives_the_process_that_started_it(attempt):
    attempt.prepare("wait")
    code = (
        "import sys; from pathlib import Path; from retep.processes import start_supervisor;"
        "print(start_supervisor(Path(sys.argv[1])).pid)"
    )
    starter = subprocess.run(
        [sys.executable, "-c", code, str(attempt.folder)],
        capture_output=True,
        text=True,
        timeout=SECONDS,
        check=True,
    )
    supervisor = attempt.process()["supervisor"]
    assert supervisor.pid == int(starter.stdout)
    attempt.agent.wait_for_launches(1)
    assert is_alive(supervisor)
    assert os.getsid(supervisor.pid) == supervisor.pid
    attempt.agent.release()
    assert attempt.result()["exit_code"] == 0


def test_terminate_stops_agent_and_grandchildren_and_records_stopped(attempt):
    attempt.prepare("grandchild")
    supervisor = attempt.start()
    wait_until(attempt.agent.children)
    os.kill(supervisor.pid, signal.SIGTERM)
    result = attempt.result()
    assert (result["stage"], result["stopped"], result["error"]) == ("agent", True, None)
    assert result["exit_code"] == -signal.SIGTERM
    assert attempt.agent.running() == []
    wait_until(lambda: not is_alive(supervisor))


def test_agent_ignoring_terminate_is_killed(attempt):
    """Also within the grace the runner gives, which leaves time to record the result."""
    attempt.prepare("ignore-term")
    supervisor = attempt.start()
    attempt.agent.wait_for_launches(1)
    stop_tree(supervisor, STOP_SECONDS)
    assert not is_alive(supervisor)
    assert attempt.agent.running() == []
    result = json.loads((attempt.folder / "result.json").read_text())
    assert (result["stopped"], result["exit_code"]) == (True, -signal.SIGKILL)


def test_child_in_its_own_session_is_stopped_too(attempt):
    code = (
        "import subprocess, sys, time;"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
        " start_new_session=True);"
        "print(child.pid, flush=True); time.sleep(60)"
    )
    attempt.prepare(command=[sys.executable, "-c", code])
    supervisor = attempt.start()
    output = attempt.folder / "output.jsonl"
    wait_until(lambda: output.exists() and output.read_text().endswith("\n"))
    child = processes.identify(int(output.read_text()))
    attempt.records.append(child)
    assert os.getsid(child.pid) == child.pid
    os.kill(supervisor.pid, signal.SIGTERM)
    assert attempt.result()["stopped"] is True
    assert not is_alive(child)


# An agent whose shell command leaves a writer in the workspace and ends.
WRITER = "(while :; do date >> written; sleep 0.1; done) > /dev/null 2>&1 & echo $!"
LEAVES_WRITER = f"""
import subprocess, sys, time
command = ["/bin/sh", "-c", {WRITER!r}]
if sys.argv[1] == "agent-group":
    subprocess.run(command)
if sys.argv[1] == "own-group":
    subprocess.run(command, process_group=0)
if sys.argv[1] == "own-session":
    subprocess.run(command, start_new_session=True)
if sys.argv[1] == "nested-session":
    code = "import subprocess; subprocess.run(" + repr(command) + ", start_new_session=True)"
    subprocess.run([sys.executable, "-c", code], start_new_session=True)
if sys.argv[2] == "stay":
    time.sleep(60)
"""
PLACES = ["agent-group", "own-group", "own-session", "nested-session"]


def start_with_writer(attempt, place, then):
    """Start an attempt whose agent leaves a writer. Return the supervisor and the writer's ID."""
    attempt.prepare(command=[sys.executable, "-c", LEAVES_WRITER, place, then])
    supervisor = attempt.start()
    output = attempt.folder / "output.jsonl"
    wait_until(lambda: output.exists() and output.read_text().endswith("\n"))
    pid = int(output.read_text())
    try:
        attempt.records.append(processes.identify(pid))
    except psutil.NoSuchProcess:
        pass
    return supervisor, pid


def assert_nothing_writes(attempt, pid):
    assert not psutil.pid_exists(pid)
    written = attempt.workspace / "written"
    size = written.stat().st_size if written.exists() else 0
    time.sleep(0.4)
    assert (written.stat().st_size if written.exists() else 0) == size


@pytest.mark.parametrize("place", PLACES)
def test_writer_left_by_an_ended_shell_is_stopped_with_the_agent(attempt, place):
    supervisor, writer = start_with_writer(attempt, place, "stay")
    wait_until((attempt.workspace / "written").exists)
    stop_tree(supervisor, STOP_SECONDS)
    result = json.loads((attempt.folder / "result.json").read_text())
    assert (result["stopped"], result["error"]) == (True, None)
    assert_nothing_writes(attempt, writer)


@pytest.mark.parametrize("place", PLACES)
def test_writer_left_by_an_ended_shell_is_gone_when_the_agent_ends(attempt, place):
    _, writer = start_with_writer(attempt, place, "end")
    result = attempt.result()
    assert (result["exit_code"], result["stopped"], result["error"]) == (0, False, None)
    assert_nothing_writes(attempt, writer)


def test_killed_supervisor_leaves_a_record_of_a_writer_in_its_own_session(attempt):
    supervisor, writer = start_with_writer(attempt, "own-session", "stay")
    file = attempt.folder / processes.DESCENDANTS_FILE
    record = processes.identify(writer)
    wait_until(lambda: file.exists() and vars(record) in json.loads(file.read_text()))
    os.kill(supervisor.pid, signal.SIGKILL)
    wait_until(lambda: not is_alive(supervisor))
    stop_tree(attempt.process()["agent"])
    assert is_alive(record)
    stop_leftovers(attempt.folder)
    assert_nothing_writes(attempt, writer)


def test_new_programs_are_recorded_before_the_next_regular_check(attempt):
    code = "import sys; from retep import supervisor; from pathlib import Path; "
    code += "supervisor.CHECK_SECONDS = 1000; supervisor.run(Path(sys.argv[1]))"
    attempt.prepare(command=[sys.executable, "-c", LEAVES_WRITER, "own-session", "stay"])
    supervisor = subprocess.Popen([sys.executable, "-c", code, str(attempt.folder)])
    try:
        wait_until((attempt.workspace / "written").exists)
        writer = processes.identify(int((attempt.folder / "output.jsonl").read_text()))
        attempt.records.append(writer)
        file = attempt.folder / processes.DESCENDANTS_FILE
        wait_until(lambda: file.exists() and vars(writer) in json.loads(file.read_text()), 3)
    finally:
        supervisor.kill()
        supervisor.wait()
    stop_tree(attempt.process()["agent"])
    assert is_alive(writer)
    stop_leftovers(attempt.folder)
    assert_nothing_writes(attempt, writer.pid)


def test_no_leftovers_without_a_record_of_them(attempt):
    stop_leftovers(attempt.folder)


def test_terminate_right_after_the_start_is_recorded(attempt):
    attempt.prepare(setup="open('made', 'w').close()")
    supervisor = attempt.start()
    os.kill(supervisor.pid, signal.SIGTERM)
    result = attempt.result()
    assert (result["stopped"], result["error"]) == (True, None)
    assert attempt.agent.launches() == []


def test_terminate_during_setup_never_starts_the_agent(attempt):
    setup = "import time; print('ready', flush=True); time.sleep(60)"
    attempt.prepare(setup=setup)
    supervisor = attempt.start()
    log = attempt.folder / "setup.log"
    wait_until(lambda: log.exists() and log.read_text() == "ready\n")
    assert attempt.process()["stage"] == "setup"
    os.kill(supervisor.pid, signal.SIGTERM)
    result = attempt.result()
    assert (result["stage"], result["stopped"]) == ("setup", True)
    assert attempt.agent.launches() == []


def test_leftover_background_child_does_not_block_the_result(attempt):
    attempt.prepare("leave-child")
    attempt.start()
    result = attempt.result()
    assert (result["exit_code"], result["stopped"]) == (0, False)
    # Nothing may still change the workspace when the result is there.
    assert len(attempt.agent.children()) == 1
    assert attempt.agent.running() == []


def test_missing_program_is_recorded_as_error(attempt):
    attempt.prepare(command=["/nowhere/agent"])
    attempt.start()
    result = attempt.result()
    assert (result["stage"], result["exit_code"], result["stopped"]) == ("agent", None, False)
    assert "/nowhere/agent" in result["error"]
    assert "\n" not in result["error"]


def test_missing_prompt_is_recorded_as_error(attempt):
    attempt.prepare()
    (attempt.folder / "prompt.txt").unlink()
    attempt.start()
    assert "prompt.txt" in attempt.result()["error"]
    assert attempt.agent.launches() == []


def test_an_attempt_is_never_started_twice(attempt):
    attempt.prepare()
    attempt.start()
    attempt.result()
    with pytest.raises(FileExistsError):
        start_supervisor(attempt.folder)
    assert len(attempt.agent.launches()) == 1


def test_supervisor_is_recorded_as_soon_as_it_is_started(attempt):
    attempt.prepare("wait", setup="pass")
    supervisor = attempt.start()
    process = attempt.process()
    assert process["supervisor"] == supervisor
    assert process["stage"] in ("setup", "agent")


def test_nothing_runs_when_the_starter_died_before_recording_the_supervisor(attempt):
    attempt.prepare()
    command = [sys.executable, "-m", "retep.supervisor", str(attempt.folder)]
    subprocess.run(command, stdin=subprocess.DEVNULL, timeout=SECONDS, check=True)
    assert attempt.agent.launches() == []
    assert not (attempt.folder / "process.json").exists()
    assert not (attempt.folder / "result.json").exists()


def test_killed_supervisor_leaves_a_record_that_stops_the_agent(attempt):
    attempt.prepare("grandchild")
    supervisor = attempt.start()
    wait_until(attempt.agent.children)
    os.kill(supervisor.pid, signal.SIGKILL)
    wait_until(lambda: not is_alive(supervisor))
    agent = attempt.process()["agent"]
    assert is_alive(agent)
    stop_tree(agent)
    assert attempt.agent.running() == []
    assert not (attempt.folder / "result.json").exists()


@pytest.mark.parametrize("moment", ["before", "after"])
def test_supervisor_killed_while_starting_the_agent(attempt, moment):
    """The new process is held right before or after it records itself, and the supervisor dies."""
    attempt.prepare("hang")
    held = attempt.folder / "held"
    code = f"""
import os, sys, time
from pathlib import Path
from retep import processes, supervisor

write_json = processes.write_json
own = os.getpid()

def hold():
    Path({str(held)!r}).write_text(str(os.getpid()) + "\\n")
    while os.getppid() == own:
        time.sleep(0.01)

def slow_write(file, data):
    if {moment!r} == "before":
        hold()
    write_json(file, data)
    if {moment!r} == "after":
        hold()

processes.write_json = slow_write
supervisor.run(Path(sys.argv[1]))
"""
    supervisor = subprocess.Popen([sys.executable, "-c", code, str(attempt.folder)])
    try:
        wait_until(lambda: held.exists() and held.read_text().endswith("\n"))
        agent = processes.identify(int(held.read_text()))
        attempt.records.append(agent)
    finally:
        supervisor.kill()
        supervisor.wait(10)
    wait_until(lambda: not is_alive(agent))
    assert attempt.agent.launches() == []


def test_ended_supervisor_leaves_no_zombie(attempt):
    attempt.prepare()
    supervisor = attempt.start()
    attempt.result()
    wait_until(lambda: not psutil.pid_exists(supervisor.pid))


def supervise_with(attempt, patch):
    """Start a supervisor in which some code has changed something first."""
    code = "import errno, os, sys, time; from pathlib import Path; "
    code += "from retep import processes, supervisor\n" + patch
    code += "\nsupervisor.run(Path(sys.argv[1]))"
    return subprocess.Popen([sys.executable, "-c", code, str(attempt.folder)])


# Writing these files fails as on a full disk, until there is a file named "space".
FULL_DISK = """
write_json = processes.write_json
def full(file, data):
    if file.name in NAMES and not (file.parent / "space").exists():
        (file.parent / ("refused-" + file.name)).touch()
        raise OSError(errno.ENOSPC, "No space left on device")
    write_json(file, data)
processes.write_json = full
"""


def test_full_disk_costs_neither_the_agent_nor_its_result(attempt):
    attempt.prepare("wait")
    names = [processes.DESCENDANTS_FILE, "result.json"]
    supervisor = supervise_with(attempt, f"NAMES = {names!r}" + FULL_DISK)
    try:
        attempt.agent.wait_for_launches(1)
        wait_until((attempt.folder / f"refused-{processes.DESCENDANTS_FILE}").exists)
        time.sleep(0.5)
        assert len(attempt.agent.running()) == 1
        attempt.agent.release()
        wait_until((attempt.folder / "refused-result.json").exists)
        time.sleep(0.5)
        assert supervisor.poll() is None
        (attempt.folder / "space").touch()
        result = attempt.result()
        assert (result["exit_code"], result["stopped"], result["error"]) == (0, False, None)
        assert supervisor.wait(SECONDS) == 0
    finally:
        supervisor.kill()
        supervisor.wait()


def test_stop_is_not_held_up_by_a_result_that_cannot_be_written(attempt):
    attempt.prepare("hang")
    supervisor = supervise_with(attempt, "NAMES = ['result.json']" + FULL_DISK)
    try:
        attempt.agent.wait_for_launches(1)
        supervisor.terminate()
        supervisor.wait(STOP_SECONDS)
        assert attempt.agent.running() == []
    finally:
        supervisor.kill()
        supervisor.wait()


def test_stop_that_arrives_as_setup_ends_is_recorded(attempt):
    attempt.prepare(setup="pass")
    patch = """
run_program = supervisor._run_program
def then_stop(*args):
    run_program(*args)
    os.kill(os.getpid(), 15)
supervisor._run_program = then_stop
"""
    supervisor = supervise_with(attempt, patch)
    try:
        result = attempt.result()
    finally:
        supervisor.wait(SECONDS)
    assert (result["stage"], result["stopped"]) == ("setup", True)
    assert attempt.agent.launches() == []


def test_what_could_not_be_stopped_is_recorded(attempt):
    attempt.prepare()
    patch = """
stop = processes.Family.stop
def incomplete(family, grace):
    stop(family, grace)
    return False
processes.Family.stop = incomplete
"""
    supervisor = supervise_with(attempt, patch)
    try:
        assert "Not everything" in attempt.result()["error"]
    finally:
        supervisor.wait(SECONDS)


def test_program_that_becomes_a_daemon_unseen_is_ended(attempt):
    """Its parents are gone at once, and the supervisor hears of no fork."""
    code = """
import os, sys, time
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        print(os.getpid(), flush=True)
        time.sleep(60)
    os._exit(0)
os.wait()
while os.path.getsize("../attempt/output.jsonl") == 0:
    time.sleep(0.01)
"""
    attempt.prepare(command=[sys.executable, "-c", code])
    deaf = "processes.Family.follow = lambda family, seconds: time.sleep(min(seconds, 0.1))"
    supervisor = supervise_with(attempt, deaf + "\nsupervisor.CHECK_SECONDS = 1000")
    try:
        result = attempt.result()
    finally:
        supervisor.wait(SECONDS)
    assert (result["exit_code"], result["error"]) == (0, None)
    assert not psutil.pid_exists(int((attempt.folder / "output.jsonl").read_text()))


def test_leftovers_are_found_by_their_marker_without_any_record(attempt):
    supervisor, writer = start_with_writer(attempt, "own-session", "stay")
    os.kill(supervisor.pid, signal.SIGKILL)
    wait_until(lambda: not is_alive(supervisor))
    (attempt.folder / processes.DESCENDANTS_FILE).unlink(missing_ok=True)
    agent = attempt.process()["agent"]
    assert stop_leftovers(attempt.folder) is True
    assert not is_alive(agent)


# Loops at the same time, each starting programs that become daemons and drop their environment.
# Each says itself who it is, with its start time, which stays the same when it becomes sleep.
MANY_DAEMONS = """
import os, sys
from retep.processes import identify
loops, starts = int(sys.argv[1]), int(sys.argv[2])
for loop in range(loops):
    if os.fork() != 0:
        continue
    for number in range(starts):
        if os.fork() == 0:
            os.setsid()
            if os.fork() == 0:
                me = identify(os.getpid())
                os.write(1, f"{me.pid} {me.started_at!r}\\n".encode())
                os.execve("/bin/sleep", ["sleep", "60"], {})
            os._exit(0)
        os.wait()
    os._exit(0)
for loop in range(loops):
    os.wait()
"""


def sandboxed(attempt, *command):
    """Return a command in a sandbox like that of an agent, which may read the mark alone."""
    folder = attempt.folder.resolve()
    mark = folder / processes.SANDBOX_MARK
    mark.mkdir()
    rules = f'(version 1)(allow default)(deny file-read* (subpath "{folder}"))'
    rules += f'(allow file-read* (subpath "{mark}"))'
    return ["/usr/bin/sandbox-exec", "-p", rules, *command]


def survivors(attempt):
    """End the daemons that still run, and return how many there were and how many had begun.

    Only the very processes that wrote down who they are. Their numbers may belong to others now.
    """
    left = 0
    lines = (attempt.folder / "output.jsonl").read_text().splitlines()
    for line in lines:
        pid, started_at = line.split()
        record = processes.ProcessRecord(int(pid), float(started_at))
        try:
            # Made before the question, so that kill refuses if the number changes hands after it.
            process = psutil.Process(record.pid)
            if is_alive(record):
                left += 1
                process.kill()
        except psutil.Error:
            pass
    return left, len(lines)


def test_only_the_very_process_that_was_noted_is_ended(attempt):
    """Two programs that look the same, both started later than the attempt's folder."""
    command = ["/bin/sleep", "60"]
    noted, bystander = subprocess.Popen(command), subprocess.Popen(command)
    try:
        own, other = processes.identify(noted.pid), processes.identify(bystander.pid)
        # The second line is a daemon that is gone, and whose number the bystander was given.
        lines = f"{own.pid} {own.started_at!r}\n{other.pid} {other.started_at - 0.01!r}\n"
        (attempt.folder / "output.jsonl").write_text(lines)
        assert survivors(attempt) == (1, 2)
        assert noted.wait(10) == -signal.SIGKILL
        assert bystander.poll() is None and processes.identify(bystander.pid) == other
    finally:
        for process in (noted, bystander):
            process.kill()
            process.wait()


def test_sandboxed_daemons_without_an_environment_are_ended_under_load(attempt):
    program = [sys.executable, "-c", MANY_DAEMONS, "6", "40"]
    attempt.prepare(command=sandboxed(attempt, *program))
    attempt.start()
    result = attempt.result()
    assert survivors(attempt) == (0, 240)
    assert (result["exit_code"], result["error"]) == (0, None)


def test_sandboxed_daemon_is_a_leftover_without_any_record(attempt):
    bystander = subprocess.Popen(["/bin/sleep", "60"])
    command = sandboxed(attempt, sys.executable, "-c", MANY_DAEMONS, "1", "1")
    try:
        with (attempt.folder / "output.jsonl").open("w") as output:
            subprocess.run(command, stdout=output, check=True, start_new_session=True)
        assert stop_leftovers(attempt.folder) is True
        assert survivors(attempt) == (0, 1)
        assert bystander.poll() is None
    finally:
        survivors(attempt)
        bystander.kill()
        bystander.wait()


# Adding to the prompt fails as on a full disk.
FULL_PROMPT = """
opened = Path.open
def full(self, mode="r", *args, **kwargs):
    if self.name == "prompt.txt" and mode == "a":
        raise OSError(errno.ENOSPC, "No space left on device")
    return opened(self, mode, *args, **kwargs)
Path.open = full
"""


def test_an_agent_that_cannot_be_told_of_a_failed_setup_is_not_started(attempt):
    attempt.prepare(setup="import sys; sys.exit(4)")
    supervisor = supervise_with(attempt, FULL_PROMPT)
    try:
        result = attempt.result()
        assert supervisor.wait(SECONDS) == 0
    finally:
        supervisor.kill()
        supervisor.wait()
    assert attempt.agent.launches() == []
    state, error, _ = attemptfiles.outcome(attempt.folder, result, None)
    assert state == "failed"
    assert error.startswith("The setup command failed (exit code 4): ")
    assert "No space left on device" in error


@pytest.mark.parametrize(
    "setup, code",
    [
        ("import os, signal; os.kill(os.getpid(), signal.SIGTERM)", -signal.SIGTERM),
        ("import os, signal; os.kill(os.getpid(), signal.SIGHUP)", -signal.SIGHUP),
        ("import os, signal; signal.signal(signal.SIGINT, signal.SIG_DFL); os.kill(os.getpid(), signal.SIGINT)", -signal.SIGINT),
        # As a shell reports a program of its own that was ended so.
        ("raise SystemExit(143)", 143),
        ("raise SystemExit(130)", 130),
        ("raise SystemExit(129)", 129),
    ],
)
def test_a_setup_that_is_ended_from_outside_starts_no_agent(attempt, setup, code):
    attempt.prepare(setup=setup)
    attempt.start()
    result = attempt.result()
    assert (result["stage"], result["exit_code"], result["stopped"]) == ("setup", code, True)
    assert attempt.agent.launches() == []
    assert not (attempt.folder / "setup.json").exists()


@pytest.mark.parametrize("setup", ["pass", "raise SystemExit(4)"])
def test_a_stop_after_setup_and_before_the_agent_is_not_the_agents(attempt, setup):
    """Recorded as the agent's, it would keep setup from ever running again."""
    attempt.prepare(setup=setup)
    patch = """
set_up = supervisor._set_up
def then_stop(*args):
    value = set_up(*args)
    os.kill(os.getpid(), 15)
    return value
supervisor._set_up = then_stop
"""
    supervisor = supervise_with(attempt, patch)
    try:
        result = attempt.result()
    finally:
        supervisor.wait(SECONDS)
    assert (result["stage"], result["stopped"]) == ("setup", True)
    assert attempt.process()["stage"] == "setup"
    assert attempt.agent.launches() == []
