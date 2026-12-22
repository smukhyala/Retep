"""Starts, recognises and stops the processes of jobs."""

import ctypes
import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import psutil

POLL_SECONDS = 0.1
# How long to wait for processes to go after they were killed.
KILL_SECONDS = 2
GO = b"go\n"
# What a supervisor saw its program start. See stop_leftovers.
DESCENDANTS_FILE = "descendants.json"
# From sys/proc_info.h: list the processes that have a given parent.
PROC_PPID_ONLY = 6
MOST_CHILDREN = 8192

_system = ctypes.CDLL(None)


@dataclass
class ProcessRecord:
    """A process. The start time tells it from a later one that was given the same ID."""

    pid: int
    started_at: float


def identify(pid: int) -> ProcessRecord:
    """Return the record of a process that is running now, or raise psutil.NoSuchProcess."""
    # The public create_time() shifts when the clock is set, but only in programs that were
    # running by then, so two programs could disagree about the same process.
    started_at = psutil.Process(pid)._proc.create_time(monotonic=True)
    return ProcessRecord(pid, started_at)


def is_alive(record: ProcessRecord) -> bool:
    """Say whether this very process is still running."""
    try:
        if identify(record.pid) != record:
            return False
        return psutil.Process(record.pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


class Family:
    """Processes and everything they start, followed so that all of it can be stopped.

    A command can move to its own session, leave a program behind and end. Nothing then ties
    that program to the agent any more, so descendants are noted while their parents still run:
    the system reports each fork, and follow() looks up the new process. One is missed only if
    its parent leaves the session and ends within the moment between the fork and that look,
    or if follow() is not being called at the time.
    """

    def __init__(self, records: list[ProcessRecord], signals: tuple[int, ...] = ()) -> None:
        """Follow the processes. follow() also returns early when one of the signals comes."""
        self.known: dict[int, ProcessRecord] = {}
        self._queue = select.kqueue()
        for number in signals:
            self._watch(number, select.KQ_FILTER_SIGNAL, 0)
        gone = []
        for record in records:
            if _is_same(record):
                self._add(record)
                self._add_children(record.pid)
            else:
                gone.append(record)
        if gone:
            table = _process_table()
            for record in gone:
                if _has_session(record, table):
                    self.known[record.pid] = record

    def close(self) -> None:
        self._queue.close()

    def follow(self, seconds: float) -> None:
        """Wait until something happens, at most the given time, and note new processes."""
        for event in self._queue.control(None, 64, seconds):
            if event.filter == select.KQ_FILTER_PROC and event.ident in self.known:
                self._add_children(event.ident)

    def refresh(self) -> None:
        """Compare with all running processes: add what is missing and drop what is gone."""
        table = _process_table()
        is_growing = True
        while is_growing:
            is_growing = False
            for pid, parent, group, session in table:
                if pid in self.known:
                    continue
                if parent in self.known or group in self.known or session in self.known:
                    if self._add_pid(pid):
                        is_growing = True
        for record in list(self.known.values()):
            if not _is_same(record) and not _has_session(record, table):
                del self.known[record.pid]

    def stop(self, grace: float) -> bool:
        """End all of it, by force after grace seconds. Return whether everything is gone."""
        if self._signal_until_gone(signal.SIGTERM, grace):
            return True
        return self._signal_until_gone(signal.SIGKILL, KILL_SECONDS)

    def _signal_until_gone(self, number: int, seconds: float) -> bool:
        """Send a signal once to every process, also to new ones, and wait for the end."""
        signalled = set()
        end = time.monotonic() + seconds
        while True:
            self.refresh()
            alive = False
            for record in list(self.known.values()):
                if not is_alive(record):
                    continue
                alive = True
                if record.pid not in signalled:
                    signalled.add(record.pid)
                    _send(record.pid, number)
            if not alive:
                return True
            if time.monotonic() >= end:
                return False
            next_look = time.monotonic() + POLL_SECONDS
            while time.monotonic() < next_look:
                self.follow(max(0, next_look - time.monotonic()))

    def _add(self, record: ProcessRecord) -> None:
        self.known[record.pid] = record
        self._watch(record.pid, select.KQ_FILTER_PROC, select.KQ_NOTE_FORK)

    def _add_pid(self, pid: int) -> bool:
        try:
            self._add(identify(pid))
        except psutil.NoSuchProcess:
            return False
        return True

    def _add_children(self, pid: int) -> None:
        """Add the running descendants of a process that are not known yet."""
        parents = [pid]
        while parents:
            for child in _children(parents.pop()):
                # It is watched before its own children are listed, so none falls in between.
                if child not in self.known and self._add_pid(child):
                    parents.append(child)

    def _watch(self, ident: int, kind: int, notes: int) -> None:
        flags = select.KQ_EV_ADD | select.KQ_EV_CLEAR
        try:
            self._queue.control([select.kevent(ident, kind, flags, notes)], 0)
        except OSError:
            # It ended just now, or runs as another user.
            pass


def stop_tree(record: ProcessRecord, grace: float = 5) -> None:
    """End the process, its group and session and all descendants, by force after grace seconds.

    A descendant in a session of its own is found only while its parents still run. Those that
    a supervisor noted earlier are stopped by the supervisor, or by stop_leftovers.
    """
    _stop([record], grace)


def stop_leftovers(attempt_folder: Path, grace: float = 5) -> None:
    """End what the program of a dead supervisor had started, as far as it was noted.

    The supervisor stops all of this itself. This is for one that was killed.
    """
    file = attempt_folder / DESCENDANTS_FILE
    if not file.exists():
        return
    records = []
    for data in json.loads(file.read_text(encoding="utf-8")):
        records.append(ProcessRecord(**data))
    _stop(records, grace)


def start_supervisor(attempt_folder: Path) -> ProcessRecord:
    """Start the supervisor of an attempt in its own session, so that it outlives Retep.

    It may start programs only once process.json names it. If Retep dies before that, the
    supervisor's stdin closes and it ends without having started anything.
    """
    folder = attempt_folder.resolve()
    launch = json.loads((folder / "launch.json").read_text(encoding="utf-8"))
    stage = "agent"
    if launch["setup"] is not None:
        stage = "setup"
    if (folder / "process.json").exists() or (folder / "result.json").exists():
        raise FileExistsError(f"The attempt in {folder} was started before.")

    # -P keeps the current folder out of the places Python imports from.
    command = [sys.executable, "-P", "-m", "retep.supervisor", str(folder)]
    # The new process inherits the blocked signal, so a stop that arrives before the
    # supervisor is ready waits for it instead of ending it without a result.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        with (folder / "errors.log").open("ab") as errors:
            process = subprocess.Popen(
                command,
                cwd=folder,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                start_new_session=True,
            )
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    try:
        record = identify(process.pid)
        write_json(
            folder / "process.json",
            {"supervisor": asdict(record), "agent": None, "stage": stage},
        )
        os.write(process.stdin.fileno(), GO)
    except BrokenPipeError:
        # It is dead already, which the caller sees as it would at any later time.
        pass
    finally:
        process.stdin.close()
        # Without this, an ended supervisor would stay a zombie as long as Retep runs.
        threading.Thread(target=process.wait, daemon=True).start()
    return record


def write_json(file: Path, data: dict) -> None:
    """Replace a file in one step, so that a reader sees the old content or the new."""
    temporary = file.with_name(file.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, file)


def _stop(records: list[ProcessRecord], grace: float) -> None:
    # The given processes come first: a supervisor must be told before its agent ends.
    family = Family(records)
    try:
        family.stop(grace)
    finally:
        family.close()


def _is_same(record: ProcessRecord) -> bool:
    """Say whether the ID still belongs to the recorded process, ended or not."""
    try:
        return identify(record.pid) == record
    except psutil.NoSuchProcess:
        return False


def _has_session(record: ProcessRecord, table: list[tuple[int, int, int, int]]) -> bool:
    """Say whether the session that a gone process led still has members."""
    if record.started_at < psutil.boot_time():
        return False
    members = []
    for pid, _, _, session in table:
        if pid == record.pid:
            # The ID was given to another process.
            return False
        if session == record.pid:
            members.append(pid)
    # The system gives no new process the ID of a session that still has members.
    for pid in members:
        try:
            return identify(pid).started_at >= record.started_at
        except psutil.NoSuchProcess:
            continue
    return False


def _send(pid: int, number: int) -> None:
    try:
        os.kill(pid, number)
    except (ProcessLookupError, PermissionError):
        # It ended just now, or runs as another user.
        pass


def _children(pid: int) -> list[int]:
    """Return the IDs of a process's children, fast enough to catch short-lived ones."""
    buffer = (ctypes.c_int * MOST_CHILDREN)()
    size = _system.proc_listpids(PROC_PPID_ONLY, pid, buffer, ctypes.sizeof(buffer))
    return buffer[: max(0, size) // ctypes.sizeof(ctypes.c_int)]


def _process_table() -> list[tuple[int, int, int, int]]:
    """Return the ID, parent, group and session of every running process."""
    table = []
    for pid in psutil.pids():
        try:
            table.append((pid, psutil.Process(pid).ppid(), os.getpgid(pid), os.getsid(pid)))
        except (psutil.Error, OSError):
            pass
    return table
