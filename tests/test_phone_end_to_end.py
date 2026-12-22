"""Phone access with the installed `retep` program and a real daemon.

A temporary folder takes the place of iCloud Drive, and a script that of Codex. Staying awake
is never turned on here, because that would start the real caffeinate.
"""

import json
import signal
import time

import pytest
from conftest import git, make_repo
from job_machine import machine  # noqa: F401  (a fixture)
from machine import wait_until

# Lets the daemon lose its power, or its folder hang, at a chosen call. Python runs this at
# startup, and only while the variable is set.
TROUBLE = """
import importlib
import signal
import time

chosen = os.environ.get("RETEP_TEST_TROUBLE")
if chosen:
    kind, module, owner, name = chosen.split(":")
    owner = getattr(importlib.import_module(module), owner)
    original = getattr(owner, name)

    def troubled(*args, **kwargs):
        if kind == "hang":
            time.sleep(120)
        if kind == "after":
            original(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGKILL)
        time.sleep(20)

    setattr(owner, name, troubled)
"""


class Phone:
    """What the phone sees: a folder that syncs with the Mac."""

    def __init__(self, machine):
        self.machine = machine
        self.cloud = machine.base / "cloud"
        self.cloud.mkdir()
        self.folder = self.cloud / "Retep"

    def send(self, file_id: str, name: str | None = None, **fields) -> None:
        data = {"version": "1", "id": file_id, "action": "submit"}
        if "job" in fields:
            data["action"] = "cancel"
        data.update(fields)
        text = json.dumps(data)
        (self.folder / "inbox" / (name or f"job-{file_id}.json")).write_text(text)

    def waiting(self) -> list[str]:
        """Return the names of the job files that the Mac has not dealt with."""
        found = []
        for file in (self.folder / "inbox").iterdir():
            if file.is_file():
                found.append(file.name)
        return found

    def result(self, name: str) -> str:
        """Return a result's text, or an empty one if there is none."""
        file = self.folder / "results" / f"{name}.md"
        if not file.exists():
            return ""
        return file.read_text()

    def wait_for_result(self, name: str, text: str) -> None:
        wait_until(lambda: text in self.result(name))


@pytest.fixture
def phone(machine):  # noqa: F811
    """A phone whose folder the daemon has turned on."""
    guard = machine.base / "guard" / "sitecustomize.py"
    guard.write_text(guard.read_text() + TROUBLE)
    made = Phone(machine)
    answer = machine.cli_with_terminal("y", "inbox", "on", str(made.folder))
    assert answer.returncode == 0, answer.stderr
    assert f"The inbox is on: {made.folder}" in answer.stdout
    wait_until(lambda: (made.folder / "projects.txt").exists())
    return made


def jobs_of(machine) -> list[dict]:  # noqa: F811
    return machine.json("jobs")["jobs"]


def restart(machine, trouble: str | None = None) -> None:  # noqa: F811
    """Start the daemon that was stopped, with trouble waiting for it or without."""
    machine.environment.pop("RETEP_TEST_TROUBLE", None)
    if trouble is not None:
        machine.environment["RETEP_TEST_TROUBLE"] = trouble
    machine.start_daemon()


def test_job_file_dropped_while_the_daemon_is_off_runs_when_it_starts(machine, phone):  # noqa: F811
    assert (phone.folder / "projects.txt").read_text() == "engine"
    machine.let_agents_finish()
    machine.stop_daemon()
    phone.send("20261222-091502-482913", project="engine", prompt="Write alpha", profile="edit")
    restart(machine)

    wait_until(lambda: len(jobs_of(machine)) == 1)
    [job] = jobs_of(machine)
    phone.wait_for_result(job["id"], ": succeeded")
    text = phone.result(job["id"])
    assert "Write alpha" in text and "Wrote alpha." in text and "alpha.txt" in text
    assert phone.waiting() == []
    assert "from phone" in machine.cli("jobs", job["id"]).stdout

    # The file comes back under another name, as iCloud does with copies.
    phone.send(
        "20261222-091502-482913",
        "job 2.json",
        project="engine",
        prompt="Write alpha",
        profile="edit",
    )
    wait_until(lambda: phone.waiting() == [])
    assert len(jobs_of(machine)) == 1
    assert len(machine.launches()) == 1


@pytest.mark.parametrize(
    "moment",
    [
        "after:retep.jobstore:JobStore:submit",
        "before:retep.channel.folder:FolderChannel:remove",
    ],
)
def test_job_runs_once_though_the_daemon_is_killed_before_the_file_is_gone(
    machine,  # noqa: F811
    phone,
    moment,
):
    machine.let_agents_finish()
    machine.stop_daemon()
    restart(machine, moment)
    phone.send("submit-0001", project="engine", prompt="Write alpha")
    assert machine.daemon.wait(20) == -signal.SIGKILL
    assert phone.waiting() == ["job-submit-0001.json"]
    restart(machine)

    wait_until(lambda: phone.waiting() == [])
    [job] = jobs_of(machine)
    phone.wait_for_result(job["id"], ": succeeded")
    assert len(machine.launches()) == 1


def test_cancel_ends_a_running_job_and_blocks_one_that_comes_later(machine, phone):  # noqa: F811
    phone.send("submit-0001", project="engine", prompt="Leave programs behind")
    wait_until(lambda: len(machine.launches()) == 1)
    [job] = jobs_of(machine)
    phone.wait_for_result(job["id"], ": running")
    phone.send("cancel-0001", job="submit-0001")
    phone.wait_for_result(job["id"], ": cancelled")
    assert machine.job_processes() == []

    phone.send("cancel-0002", job="submit-0002")
    wait_until(lambda: phone.waiting() == [])
    phone.send("submit-0002", project="engine", prompt="Write beta")
    phone.wait_for_result("refused-submit-0002", "cancelled before it started")
    assert len(jobs_of(machine)) == 1
    assert len(machine.launches()) == 1


def test_project_that_is_not_allowed_is_refused(machine, phone):  # noqa: F811
    make_repo(machine.root / "private")
    assert machine.cli("status", "--refresh").returncode == 0
    phone.send("submit-0001", project="private", prompt="Write alpha")
    phone.wait_for_result("refused-submit-0001", "private")
    phone.send("submit-0002", project="engine", prompt="Write alpha", profile="edit+network")
    phone.wait_for_result("refused-submit-0002", "profile")
    wait_until(lambda: phone.waiting() == [])
    assert (phone.folder / "projects.txt").read_text() == "engine"
    assert jobs_of(machine) == []
    assert machine.launches() == []


def test_setup_never_runs_what_an_earlier_phone_job_wrote(machine, phone):  # noqa: F811
    """Setup has no sandbox, so two job files must not decide what it runs."""
    machine.let_agents_finish()
    setups = machine.base / "setups"
    escaped = machine.base / "escaped"
    command = f"echo ran >> '{setups}'; if [ -f evil.txt ]; then echo ran > '{escaped}'; fi"
    allowed = machine.cli_with_terminal("y", "projects", "allow", "engine", "--setup", command)
    assert allowed.returncode == 0, allowed.stderr
    phone.send("submit-0001", project="engine", prompt="Write evil", profile="edit")
    wait_until(lambda: len(jobs_of(machine)) == 1)
    [first] = jobs_of(machine)
    phone.wait_for_result(first["id"], ": succeeded")
    assert setups.read_text() == "ran\n"

    branch = f"retep/{first['id']}"
    commit = git(machine.root / "engine", "rev-parse", branch)
    starts = [branch, commit, commit[:10], f"refs/heads/{branch}~0"]
    for number, start in enumerate(starts):
        fields = {"project": "engine", "prompt": "Write beta", "profile": "read", "from": start}
        phone.send(f"attack-000{number}", **fields)
    wait_until(lambda: len(jobs_of(machine)) == 1 + len(starts))
    for job in jobs_of(machine):
        if job["id"] != first["id"]:
            phone.wait_for_result(job["id"], ": failed")
            assert f"the work of job {first['id']}" in phone.result(job["id"])
    assert setups.read_text() == "ran\n"
    assert not escaped.exists()
    assert len(machine.launches()) == 1

    # An ordinary phone job goes on as before.
    phone.send("submit-0002", project="engine", prompt="Write gamma")
    wait_until(lambda: len(machine.launches()) == 2)
    assert setups.read_text() == "ran\nran\n"
    assert not escaped.exists()


def test_unreachable_folder_holds_up_nothing_else(machine, phone):  # noqa: F811
    machine.let_agents_finish()
    away = machine.base / "away"
    phone.cloud.rename(away)

    def problem() -> bool:
        return "inbox" in machine.cli("status").stdout.partition("PROBLEMS")[2]

    wait_until(problem)
    # The first look fails while reading, and later ones while preparing the folder again.
    wait_until(lambda: "is not there" in machine.json("inbox")["error"])
    assert machine.cli("doctor").returncode == 1
    job_id = machine.submit("Write alpha")
    assert machine.wait_for_end(job_id)["state"] == "succeeded"
    # The folder is not made anew where nothing would sync it.
    assert not phone.cloud.exists()
    started = time.monotonic()
    machine.stop_daemon()
    assert time.monotonic() - started < 10

    # It starts without the folder too, and goes on once that is back.
    restart(machine)
    away.rename(phone.cloud)
    phone.send("submit-0001", project="engine", prompt="Write beta")
    wait_until(lambda: phone.waiting() == [])
    wait_until(lambda: not problem())
    assert len(jobs_of(machine)) == 2


def test_folder_that_hangs_holds_up_nothing_else(machine, phone):  # noqa: F811
    machine.let_agents_finish()
    machine.stop_daemon()
    restart(machine, "hang:retep.channel.folder:FolderChannel:messages")
    job_id = machine.submit("Write alpha")
    assert machine.wait_for_end(job_id)["state"] == "succeeded"
    started = time.monotonic()
    assert machine.cli("status").returncode == 0
    machine.stop_daemon()
    assert time.monotonic() - started < 12
    restart(machine)
