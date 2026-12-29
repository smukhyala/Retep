"""Starts, recognises and stops the processes of jobs."""

import ctypes
import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import NamedTuple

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
# From sys/proc_info_private.h: a process's own version, and that of the one that forked it.
PROC_PIDUNIQIDENTIFIERINFO = 17
VERSIONS = struct.Struct("16x8x8xii16x")
# From sandbox.h: ask about a path, and do not log a refusal.
SANDBOX_FILTER_PATH = 1
SANDBOX_CHECK_NO_REPORT = 0x40000000
# From sys/un.h: the process at the other end of a Unix socket.
SOL_LOCAL = 0
LOCAL_PEERPID = 2
# In the environment of an attempt's programs: its folder. What they start inherits it.
MARKER = "RETEP_ATTEMPT"
# In an attempt's folder: an empty folder that the sandbox of its agent, and no other, can read.
SANDBOX_MARK = "sandbox-mark"

_system = ctypes.CDLL(None)
# Declared, because the path that follows these is passed as a variable argument.
_system.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]


@dataclass
class ProcessRecord:
    """A process. The start time tells it from a later one that was given the same ID."""

    pid: int
    started_at: float


class Row(NamedTuple):
    """What the system says of one running process."""

    pid: int
    parent: int
    group: int
    session: int
    version: int
    parent_version: int  # of the process that forked it, also after that one has ended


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
    the system reports each fork, and follow() looks up the new process.

    refresh() finds what follow() missed. The system remembers which process forked another by
    a version, which no other process gets and which changes when it runs another program. If
    that one was never seen either, the marker in the environment still tells whose it is.

    A program can hide its environment, as macOS's own do, or clear it. What an agent runs in
    its sandbox is found all the same: a process cannot leave its sandbox, and that of an
    attempt is the only one that can read SANDBOX_MARK and not the folder around it. Only what
    was started outside a sandbox, as by a setup command, can still be missed, if also the
    process that forked it had ended before it was seen.
    """

    def __init__(
        self,
        records: list[ProcessRecord],
        signals: tuple[int, ...] = (),
        marker: str | None = None,
    ) -> None:
        """Follow the processes, and all that belong to the attempt whose folder marker is.

        follow() also returns early when one of the signals comes.
        """
        self.known: dict[int, ProcessRecord] = {}
        self._versions: set[int] = set()  # of everything that was ever known
        self._marker = marker
        self._looked_at: dict[int, int] = {}  # versions by ID, of those without the marker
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
                self._note_version(self.known[event.ident])
                self._add_children(event.ident)

    def refresh(self) -> None:
        """Compare with all running processes: add what is missing and drop what is gone."""
        table = _process_table()
        for record in list(self.known.values()):
            # Before anything is matched by ID: a reused one says nothing about its children.
            if _is_reused(record):
                del self.known[record.pid]
            else:
                self._note_version(record)
        self._add_marked(table)
        is_growing = True
        while is_growing:
            is_growing = False
            for row in table:
                if row.pid in self.known:
                    continue
                is_ours = row.parent in self.known or row.parent_version in self._versions
                if is_ours or row.group in self.known or row.session in self.known:
                    if self._add_pid(row.pid):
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
        was_quiet = False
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
                if was_quiet:
                    return True
                # One may have started another and ended since the look at all processes.
                was_quiet = True
                continue
            was_quiet = False
            if time.monotonic() >= end:
                return False
            next_look = time.monotonic() + POLL_SECONDS
            while time.monotonic() < next_look:
                self.follow(max(0, next_look - time.monotonic()))

    def _add(self, record: ProcessRecord) -> None:
        self.known[record.pid] = record
        notes = select.KQ_NOTE_FORK | select.KQ_NOTE_EXEC
        self._watch(record.pid, select.KQ_FILTER_PROC, notes)
        self._note_version(record)

    def _note_version(self, record: ProcessRecord) -> None:
        version = _versions(record.pid)[0]
        # Checked afterwards, so the version was not that of a later process with the ID.
        if version != 0 and _is_same(record):
            self._versions.add(version)

    def _add_marked(self, table: list[Row]) -> None:
        """Add every process that has the marker in its environment, or the attempt's sandbox."""
        if self._marker is None:
            return
        for row in table:
            if row.pid in self.known:
                continue
            if _has_sandbox_of(row.pid, self._marker):
                self._add_pid(row.pid)
                continue
            if self._looked_at.get(row.pid) == row.version:
                continue
            if _marker_of(row.pid) == self._marker:
                self._add_pid(row.pid)
            else:
                self._looked_at[row.pid] = row.version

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


def stop_tree(record: ProcessRecord, grace: float = 5) -> bool:
    """End the process, its group and session and all descendants, by force after grace seconds.

    A descendant in a session of its own is found only while its parents still run. Those that
    a supervisor noted earlier are stopped by the supervisor, or by stop_leftovers.
    Returns whether everything found is gone.
    """
    return _stop([record], grace)


def ask_to_end(record: ProcessRecord) -> bool:
    """Send a process SIGTERM without waiting for it. Return whether it was there to get it."""
    if not is_alive(record):
        return False
    try:
        os.kill(record.pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    return True


def stop_leftovers(attempt_folder: Path, grace: float = 5) -> bool:
    """End what the program of a dead supervisor had started, as far as it can be recognised.

    The supervisor stops all of this itself. This is for one that was killed. Returns whether
    everything found is gone.
    """
    return _stop(descendants(attempt_folder), grace, str(attempt_folder.resolve()))


def save_descendants(family: Family, attempt_folder: Path) -> bool:
    """Write what a family holds for stop_leftovers, and say whether that was possible."""
    records = []
    for record in family.known.values():
        records.append(asdict(record))
    try:
        write_json(attempt_folder / DESCENDANTS_FILE, records)
    except OSError:
        return False
    return True


def descendants(attempt_folder: Path) -> list[ProcessRecord]:
    """Return what a supervisor noted of its program and what that started."""
    file = attempt_folder / DESCENDANTS_FILE
    records = []
    if file.exists():
        for data in json.loads(file.read_text(encoding="utf-8")):
            records.append(ProcessRecord(**data))
    return records


def start_supervisor(attempt_folder: Path) -> ProcessRecord:
    """Start the supervisor of an attempt in its own session, so that it outlives Retep.

    It may start programs only once process.json names it. If Retep dies before that, the
    supervisor's stdin closes and it ends without having started anything.
    """
    folder = attempt_folder.resolve()
    launch = json.loads((folder / "launch.json").read_text(encoding="utf-8"))
    stage = "agent"
    # A launch from before teams has no start_at.
    if launch["setup"] is not None or launch.get("start_at") is not None:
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


def _stop(records: list[ProcessRecord], grace: float, marker: str | None = None) -> bool:
    # The given processes come first: a supervisor must be told before its agent ends.
    family = Family(records, marker=marker)
    try:
        return family.stop(grace)
    finally:
        family.close()


def _is_same(record: ProcessRecord) -> bool:
    """Say whether the ID still belongs to the recorded process, ended or not."""
    try:
        return identify(record.pid) == record
    except psutil.NoSuchProcess:
        return False


def _is_reused(record: ProcessRecord) -> bool:
    """Say whether the ID now belongs to another process."""
    try:
        return identify(record.pid) != record
    except psutil.NoSuchProcess:
        return False


def _has_session(record: ProcessRecord, table: list[Row]) -> bool:
    """Say whether the session that a gone process led still has members."""
    if record.started_at < psutil.boot_time():
        return False
    members = []
    for row in table:
        if row.pid == record.pid:
            # The ID was given to another process.
            return False
        if row.session == record.pid:
            members.append(row.pid)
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


def _versions(pid: int) -> tuple[int, int]:
    """Return the versions of a process and of the one that forked it, or zeros."""
    buffer = ctypes.create_string_buffer(VERSIONS.size)
    # The 1 includes a process that has ended but was not waited for.
    size = _system.proc_pidinfo(
        pid, PROC_PIDUNIQIDENTIFIERINFO, ctypes.c_uint64(1), buffer, VERSIONS.size
    )
    if size != VERSIONS.size:
        return 0, 0
    return VERSIONS.unpack(buffer.raw)


def _marker_of(pid: int) -> str | None:
    try:
        return psutil.Process(pid).environ().get(MARKER)
    except (psutil.Error, OSError, SystemError):
        # It ended, or its environment is hidden. psutil raises SystemError for some that end
        # during the call.
        return None


def _has_sandbox_of(pid: int, attempt_folder: str) -> bool:
    """Say whether a process is in the sandbox of this attempt's agent."""
    # Without a sandbox, or in one that is not about these files, it can read both.
    if _can_read(pid, attempt_folder):
        return False
    # Asked last, because for a process that is ending the answer is always no. In the other
    # order, any program that ended in between would look like the agent's.
    return _can_read(pid, f"{attempt_folder}/{SANDBOX_MARK}")


def peer_can_read(connection: socket.socket, folder: Path) -> bool:
    """Say whether the program at the other end of a Unix socket may read a folder.

    The answer for one in a sandbox that closes the folder is no, and so it is for one that
    has already ended.
    """
    try:
        pid = connection.getsockopt(SOL_LOCAL, LOCAL_PEERPID)
    except OSError:
        return False
    return _can_read(pid, str(folder))


def _can_read(pid: int, path: str) -> bool:
    """Say whether the sandbox of a process, if it has one, lets it read an existing path."""
    filter_type = SANDBOX_FILTER_PATH | SANDBOX_CHECK_NO_REPORT
    given = ctypes.c_char_p(os.fsencode(path))
    return _system.sandbox_check(pid, b"file-read-data", filter_type, given) == 0


def _process_table() -> list[Row]:
    """Return a row for every running process."""
    table = []
    for pid in psutil.pids():
        try:
            parent = psutil.Process(pid).ppid()
            table.append(Row(pid, parent, os.getpgid(pid), os.getsid(pid), *_versions(pid)))
        except (psutil.Error, OSError):
            pass
    return table
