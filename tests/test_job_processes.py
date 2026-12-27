"""Recognising and stopping processes. Every process here is started by the test itself."""

import os
import signal
import subprocess
import sys
import time

import psutil
import pytest

from retep import processes
from retep.processes import ProcessRecord, identify, is_alive, stop_tree

LIFETIME = 60
SLEEP = f"import time; time.sleep({LIFETIME})"

# Starts a child, notes its ID in the file given, and then sleeps or ends.
PARENT = f"""
import subprocess, sys, time
child = subprocess.Popen(
    [sys.executable, "-c", {SLEEP!r}], start_new_session=sys.argv[2] == "own-session"
)
with open(sys.argv[1], "w") as handle:
    handle.write(str(child.pid) + "\\n")
if sys.argv[3] == "stay":
    time.sleep({LIFETIME})
"""

IGNORES_TERM = f"""
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print("ready", flush=True)
time.sleep({LIFETIME})
"""


@pytest.fixture
def start():
    """Start Python code as the leader of its own session. It is ended after the test."""
    started = []

    def run(code, *args, **options):
        command = [sys.executable, "-c", code]
        for arg in args:
            command.append(str(arg))
        process = subprocess.Popen(command, start_new_session=True, **options)
        started.append(process)
        return process

    yield run
    for process in started:
        if process.poll() is None:
            process.kill()
        process.wait(10)
        if process.stdout is not None:
            process.stdout.close()


@pytest.fixture
def child_of(tmp_path):
    """Wait for the ID that PARENT notes. The child is ended after the test."""
    records = []

    def read():
        file = tmp_path / "child"
        end = time.monotonic() + 10
        while not (file.exists() and file.read_text().endswith("\n")):
            assert time.monotonic() < end
            time.sleep(0.02)
        record = identify(int(file.read_text()))
        records.append(record)
        return record

    yield read
    for record in records:
        if is_alive(record):
            os.kill(record.pid, signal.SIGKILL)


def test_identify_gives_the_same_record_each_time(start):
    process = start(SLEEP)
    record = identify(process.pid)
    assert identify(process.pid) == record
    assert abs(record.started_at - time.time()) < 60
    assert is_alive(record)


def test_record_does_not_depend_on_a_changed_clock(start, monkeypatch):
    process = start(SLEEP)
    record = identify(process.pid)
    monkeypatch.setattr(psutil._psplatform, "INIT_BOOT_TIME", psutil.boot_time() - 100)
    assert is_alive(record)


def test_ended_process_is_not_alive_even_before_it_is_reaped(start):
    process = start("pass")
    record = identify(process.pid)
    os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
    assert not is_alive(record)
    process.wait(10)
    assert not is_alive(record)
    with pytest.raises(psutil.NoSuchProcess):
        identify(process.pid)


def test_reused_pid_is_never_signalled(start, monkeypatch):
    process = start(SLEEP)
    record = identify(process.pid)
    sent = []
    earlier = ProcessRecord(process.pid, record.started_at - 1)
    assert not is_alive(earlier)
    with monkeypatch.context() as patch:
        patch.setattr(processes.os, "kill", lambda pid, number: sent.append(pid))
        stop_tree(earlier, 0.1)
    assert sent == []
    assert process.poll() is None


def test_stop_tree_asks_first(start):
    process = start(SLEEP)
    began = time.monotonic()
    stop_tree(identify(process.pid), 10)
    assert process.wait(10) == -signal.SIGTERM
    assert time.monotonic() - began < 8


def test_stop_tree_kills_what_ignores_the_request(start):
    process = start(IGNORES_TERM, stdout=subprocess.PIPE)
    process.stdout.readline()
    stop_tree(identify(process.pid), 0.3)
    assert process.wait(10) == -signal.SIGKILL


@pytest.mark.parametrize("session", ["same-session", "own-session"])
def test_stop_tree_ends_children(start, child_of, tmp_path, session):
    process = start(PARENT, tmp_path / "child", session, "stay")
    child = child_of()
    stop_tree(identify(process.pid))
    assert not is_alive(child)
    process.wait(10)


def test_stop_tree_ends_the_group_of_an_ended_process(start, child_of, tmp_path):
    process = start(PARENT, tmp_path / "child", "same-session", "end")
    record = identify(process.pid)
    child = child_of()
    process.wait(10)
    assert is_alive(child)
    # A record from before the last restart of the Mac says nothing about today's processes.
    stop_tree(ProcessRecord(record.pid, psutil.boot_time() - 1))
    assert is_alive(child)
    stop_tree(record)
    assert not is_alive(child)


@pytest.mark.parametrize("ending", ["stay", "end"])
def test_stop_tree_ends_the_session_when_a_group_leader_is_gone(start, child_of, tmp_path, ending):
    code = f"""
import subprocess, sys, time
command = [sys.executable, "-c", {PARENT!r}, sys.argv[1], "same-session", "end"]
subprocess.run(command, process_group=0)
if sys.argv[2] == "stay":
    time.sleep({LIFETIME})
"""
    process = start(code, tmp_path / "child", ending)
    record = identify(process.pid)
    child = child_of()
    if ending == "end":
        process.wait(10)
    else:
        leader = os.getpgid(child.pid)
        while psutil.pid_exists(leader):
            time.sleep(0.02)
    assert os.getpgid(child.pid) != process.pid
    stop_tree(record)
    assert not is_alive(child)
    process.wait(10)


def test_family_forgets_what_is_gone(start):
    process = start(SLEEP)
    family = processes.Family([identify(process.pid)])
    try:
        assert list(family.known) == [process.pid]
        process.kill()
        process.wait(10)
        family.refresh()
        assert family.known == {}
    finally:
        family.close()


def test_stop_tree_spares_the_group_a_process_only_belongs_to(start):
    bystander = start(SLEEP)
    member = subprocess.Popen([sys.executable, "-c", SLEEP], process_group=0)
    try:
        # The member's own child shares its group without leading it.
        second = subprocess.Popen([sys.executable, "-c", SLEEP], process_group=member.pid)
        stop_tree(identify(second.pid))
        assert second.wait(10) == -signal.SIGTERM
        assert member.poll() is None
        assert bystander.poll() is None
    finally:
        member.kill()
        member.wait(10)


# Its child moves to a session of its own, and this program ends when told to.
DAEMONIZES = f"""
import os, sys, time
sys.stdin.readline()
if os.fork() == 0:
    os.setsid()
    with open(sys.argv[1], "w") as handle:
        handle.write(str(os.getpid()) + "\\n")
    time.sleep({LIFETIME})
    os._exit(0)
"""


def test_family_finds_a_child_whose_fork_it_did_not_see(start, child_of, tmp_path):
    process = start(DAEMONIZES, tmp_path / "child", stdin=subprocess.PIPE)
    family = processes.Family([identify(process.pid)])
    try:
        process.stdin.write(b"go\n")
        process.stdin.close()
        child = child_of()
        process.wait(10)
        assert os.getsid(child.pid) == child.pid and psutil.Process(child.pid).ppid() == 1
        family.refresh()
        assert family.known.get(child.pid) == child
        assert family.stop(5)
        assert not is_alive(child)
    finally:
        family.close()


def test_child_of_a_process_with_a_reused_id_is_spared(start, child_of, tmp_path):
    process = start(PARENT, tmp_path / "child", "same-session", "stay")
    child = child_of()
    record = identify(process.pid)
    family = processes.Family([])
    try:
        # What was known by this ID ended, and another process has it now.
        family.known[process.pid] = ProcessRecord(process.pid, record.started_at - 1)
        assert family.stop(0.1)
        assert family.known == {}
    finally:
        family.close()
    assert is_alive(child) and process.poll() is None


def test_stranger_that_ends_while_its_sandbox_is_checked_is_spared(
    start, child_of, tmp_path, monkeypatch
):
    process = start(PARENT, tmp_path / "child", "own-session", "stay")
    child = child_of()
    assert os.getsid(child.pid) == child.pid
    attempt_folder = tmp_path / "attempt"
    (attempt_folder / processes.SANDBOX_MARK).mkdir(parents=True)
    can_read = processes._can_read
    asked = []

    def ends_after_the_first_question(pid, path):
        answer = can_read(pid, path)
        if pid == process.pid:
            if not asked:
                process.kill()
                # Not waited for, so that it can still be identified.
                os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
            asked.append(path)
        return answer

    monkeypatch.setattr(processes, "_can_read", ends_after_the_first_question)
    family = processes.Family([], marker=str(attempt_folder.resolve()))
    try:
        family.refresh()
        assert asked
        assert process.pid not in family.known
        assert child.pid not in family.known
    finally:
        family.close()
    assert is_alive(child)


def test_session_older_than_the_record_is_not_its_own(start):
    process = start(SLEEP)
    member = identify(process.pid)
    gone = 999_999
    row = processes.Row(process.pid, 1, gone, gone, 1, 1)
    assert processes._has_session(ProcessRecord(gone, member.started_at - 1), [row])
    assert not processes._has_session(ProcessRecord(gone, member.started_at + 1), [row])


def test_stop_tree_says_whether_everything_is_gone(start, monkeypatch):
    process = start(SLEEP)
    record = identify(process.pid)
    with monkeypatch.context() as patch:
        # As for a process of another user.
        patch.setattr(processes, "_send", lambda pid, number: None)
        patch.setattr(processes, "KILL_SECONDS", 0.1)
        assert stop_tree(record, 0.1) is False
    assert stop_tree(record) is True


def test_a_program_that_ends_while_its_environment_is_read_is_passed_over(monkeypatch):
    def environ(process):
        # What psutil raises on macOS when the process goes away during the call.
        raise SystemError("proc_environ returned a result with an exception set")

    monkeypatch.setattr(psutil.Process, "environ", environ)
    assert processes._marker_of(os.getpid()) is None
