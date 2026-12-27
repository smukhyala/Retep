"""Runs one attempt: its setup command, then its agent. Started as its own program.

    python -m retep.supervisor <attempt folder>

processes.start_supervisor starts it, and then writes a line to its stdin. Without that line
the supervisor ends and does nothing, because whoever started it died before recording it.

It reads two files from the attempt folder, which the runner writes before starting it:

    prompt.txt     given to the agent on stdin
    launch.json    {"setup": {"command": [str], "environment": {}} | null,
                    "agent": {"command": [str], "environment": {}},
                    "folder": str,    the folder both run in
                    "message": str | null}    what the person asked of this attempt; the
                                      supervisor does not need it

and writes these:

    process.json   {"supervisor": ProcessRecord, "agent": ProcessRecord | null,
                    "stage": "setup" | "agent"}    replaced in one step at each stage
    setup.log      all output of the setup command
    output.jsonl   the agent's stdout
    errors.log     the agent's stderr
    descendants.json    [ProcessRecord]: the running program and what it started, new ones
                    within SAVE_SECONDS, for processes.stop_leftovers
    result.json    {"stage": "setup" | "agent", "exit_code": int | null, "stopped": bool,
                    "error": str | null, "finished_at": float}    written once, in one step

A ProcessRecord is {"pid": int, "started_at": float}. "agent" is the program that is
running now, so in the setup stage it is the setup command. SIGTERM stops the attempt.

The supervisor may be killed at any moment. A program therefore records itself in process.json
before it begins, so that whoever finds the supervisor dead can stop what it left behind.
What a program leaves running, in its own session or another, is ended with it. To recognise
it, each program also gets the variable processes.MARKER, which holds the attempt folder. The
agent's sandbox can read the folder processes.SANDBOX_MARK, which the runner makes there.

A disk that is full for a while must not cost the agent's work: descendants.json is only a
safety net, so it is written when that is possible again, and so is result.json.
"""

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from retep import processes

# With processes.KILL_SECONDS and the time to record the result, this has to stay below
# attemptfiles.STOP_SECONDS, which is how long Retep waits for a supervisor to end.
GRACE_SECONDS = 3
SIGNALS = {signal.SIGTERM, signal.SIGCHLD}
# How often to look through all processes and save which ones belong to the program.
CHECK_SECONDS = 2
# New processes are saved sooner, but not more often than this.
SAVE_SECONDS = 0.25
# How long to go on trying to write the result, and how long once a stop was requested.
RESULT_SECONDS = 3600
STOPPED_RESULT_SECONDS = 1


@dataclass
class Result:
    """The content of result.json."""

    stage: str
    exit_code: int | None = None
    stopped: bool = False
    error: str | None = None
    finished_at: float = 0


def run(attempt_folder: Path) -> None:
    """Run the attempt described in the folder and record its result there.

    It needs a process of its own, because it changes how signals are handled.
    """
    # Signals stay blocked for good, so that a stop at any moment stays pending until
    # _stop_requested sees it.
    signal.signal(signal.SIGCHLD, _do_nothing)
    signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)

    result = Result("agent")
    try:
        launch = json.loads((attempt_folder / "launch.json").read_text(encoding="utf-8"))
        is_ready = True
        if launch["setup"] is not None:
            result = Result("setup")
            _run_program(attempt_folder, launch, result)
            if _stop_requested():
                result.stopped = True
            is_ready = result.exit_code == 0 and not result.stopped and result.error is None
        if is_ready:
            result = Result("agent")
            _run_program(attempt_folder, launch, result)
    except Exception as error:
        result.error = f"The supervisor failed: {error!r}"
    result.finished_at = time.time()
    _record(result, attempt_folder)


def main() -> None:
    """Run the attempt whose folder is the program's only argument."""
    if sys.stdin.buffer.readline() == processes.GO:
        run(Path(sys.argv[1]))


def _record(result: Result, attempt_folder: Path) -> None:
    """Write result.json. If the disk is full, wait for space: without it the work is lost."""
    began = time.monotonic()
    while True:
        try:
            processes.write_json(attempt_folder / "result.json", asdict(result))
            return
        except OSError:
            limit = RESULT_SECONDS
            if _stop_requested():
                limit = STOPPED_RESULT_SECONDS
            if time.monotonic() - began >= limit:
                raise
        time.sleep(0.25)


def _run_program(attempt_folder: Path, launch: dict, result: Result) -> None:
    """Run the program of result.stage to its end, and note in result how it went."""
    if _stop_requested():
        result.stopped = True
        return
    try:
        process = _start(attempt_folder, launch, result.stage)
    except (OSError, subprocess.SubprocessError) as error:
        result.error = f"The {result.stage} command could not start: {error}"
        return
    record = processes.identify(process.pid)
    family = processes.Family([record], tuple(SIGNALS), str(attempt_folder.resolve()))
    try:
        try:
            result.stopped = _wait(process.pid, family, attempt_folder)
        finally:
            is_gone = family.stop(GRACE_SECONDS)
            _save(family, attempt_folder)
    finally:
        family.close()
    if not is_gone:
        result.error = f"Not everything the {result.stage} command started could be stopped."
    try:
        result.exit_code = process.wait(1)
    except subprocess.TimeoutExpired:
        result.error = f"The {result.stage} command could not be stopped."


def _start(attempt_folder: Path, launch: dict, stage: str) -> subprocess.Popen:
    """Start the program of a stage in its own session, with its output going to files."""
    supervisor = processes.identify(os.getpid())
    environment = dict(launch[stage]["environment"])
    environment[processes.MARKER] = str(attempt_folder.resolve())

    def record_first() -> None:
        """Run in the new process, before it becomes the program."""
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        agent = processes.identify(os.getpid())
        processes.write_json(
            attempt_folder / "process.json",
            {"supervisor": asdict(supervisor), "agent": asdict(agent), "stage": stage},
        )
        # If the supervisor died before the record was in place, someone may have seen its
        # death without the record. If it dies from here on, the record is there to be found.
        if os.getppid() != supervisor.pid:
            os._exit(1)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)

    if stage == "setup":
        stdin_file = Path(os.devnull)
        stdout_file = attempt_folder / "setup.log"
        stderr_file = stdout_file
    else:
        stdin_file = attempt_folder / "prompt.txt"
        stdout_file = attempt_folder / "output.jsonl"
        stderr_file = attempt_folder / "errors.log"
    with (
        stdin_file.open("rb") as stdin,
        stdout_file.open("ab") as stdout,
        stderr_file.open("ab") as stderr,
    ):
        return subprocess.Popen(
            launch[stage]["command"],
            env=environment,
            cwd=launch["folder"],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
            # Unsafe only in programs with several threads. The supervisor has one.
            preexec_fn=record_first,
        )


def _wait(pid: int, family: processes.Family, attempt_folder: Path) -> bool:
    """Wait until a program ends or a stop is requested. Return whether it was a stop."""
    next_check = time.monotonic() + CHECK_SECONDS
    next_save = time.monotonic()
    saved = {}
    while True:
        # WNOWAIT keeps the ended program's ID reserved while its group is being stopped.
        has_ended = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
        if has_ended or _stop_requested():
            return _stop_requested()
        if time.monotonic() >= next_check:
            family.refresh()
            next_check = time.monotonic() + CHECK_SECONDS
        wake = next_check
        if family.known != saved:
            if time.monotonic() >= next_save:
                if _save(family, attempt_folder):
                    saved = dict(family.known)
                next_save = time.monotonic() + SAVE_SECONDS
            else:
                wake = min(next_check, next_save)
        family.follow(max(0, wake - time.monotonic()))


def _save(family: processes.Family, attempt_folder: Path) -> bool:
    """Write descendants.json, and say whether that was possible."""
    records = []
    for record in family.known.values():
        records.append(asdict(record))
    try:
        processes.write_json(attempt_folder / processes.DESCENDANTS_FILE, records)
    except OSError:
        return False
    return True


def _stop_requested() -> bool:
    return signal.SIGTERM in signal.sigpending()


def _do_nothing(number, frame) -> None:
    pass


if __name__ == "__main__":
    main()
