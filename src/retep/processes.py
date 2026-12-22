"""Starts, recognises and stops the processes of jobs."""

import json
import os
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


def stop_tree(record: ProcessRecord, grace: float = 5) -> None:
    """End the process, its group and all descendants, by force after grace seconds.

    A process whose parents have all ended is found only by its group.
    """
    if not _is_ours(record):
        return
    # The process itself comes first: a supervisor must be told before its agent ends.
    found = {record.pid: record}
    if not _signal_until_gone(found, signal.SIGTERM, grace):
        _signal_until_gone(found, signal.SIGKILL, KILL_SECONDS)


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


def _is_ours(record: ProcessRecord) -> bool:
    """Say whether the process, or if it is gone, the group it led, is still the recorded one."""
    try:
        return identify(record.pid) == record
    except psutil.NoSuchProcess:
        pass
    if record.started_at < psutil.boot_time():
        return False
    # The system gives no new process the ID of a group that still has members.
    for pid, _, group in _process_table():
        if group == record.pid:
            try:
                in_session = os.getsid(pid) == record.pid
                return in_session and identify(pid).started_at >= record.started_at
            except (OSError, psutil.NoSuchProcess):
                continue
    return False


def _signal_until_gone(found: dict[int, ProcessRecord], number: int, seconds: float) -> bool:
    """Send a signal once to everything in found and all it starts, and wait for the end."""
    signalled = set()
    end = time.monotonic() + seconds
    while True:
        _add_relatives(found)
        alive = False
        for record in list(found.values()):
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
        time.sleep(POLL_SECONDS)


def _send(pid: int, number: int) -> None:
    try:
        os.kill(pid, number)
    except (ProcessLookupError, PermissionError):
        # It ended just now, or runs as another user.
        pass


def _add_relatives(found: dict[int, ProcessRecord]) -> None:
    """Add the descendants of the processes in found, and the groups they lead."""
    table = _process_table()
    is_growing = True
    while is_growing:
        is_growing = False
        for pid, parent, group in table:
            if pid in found:
                continue
            if parent in found or group in found:
                try:
                    found[pid] = identify(pid)
                    is_growing = True
                except psutil.NoSuchProcess:
                    pass


def _process_table() -> list[tuple[int, int, int]]:
    """Return the ID, parent and group of every running process."""
    table = []
    for pid in psutil.pids():
        try:
            table.append((pid, psutil.Process(pid).ppid(), os.getpgid(pid)))
        except (psutil.Error, OSError):
            pass
    return table
