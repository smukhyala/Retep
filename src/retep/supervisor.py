"""Runs one attempt: its setup command, then its agent. Started as its own program.

    python -m retep.supervisor <attempt folder>

processes.start_supervisor starts it, and then writes a line to its stdin. Without that line
the supervisor ends and does nothing, because whoever started it died before recording it.

It reads two files from the attempt folder, which the runner writes before starting it:

    prompt.txt     given to the agent on stdin; after a failed setup, the supervisor adds to it
                   attemptfiles.SETUP_TOLD
    launch.json    {"setup": {"command": [str], "environment": {}} | null,
                    "agent": {"command": [str], "environment": {}},
                    "folder": str,    the folder both run in
                    "message": str | null,    what the person asked of this attempt
                    "left_out": str | null,    why there is no setup, though the project has
                                      one. The supervisor needs neither of these two
                    "start_at": {"workspace": {}, "commit": str} | null}    for an agent of a
                                      team, whose copy no agent has worked in yet: the copy, as
                                      isolation.as_text gives it, and the commit to bring it to
                                      after setup. May be missing

and writes these:

    process.json   {"supervisor": ProcessRecord, "agent": ProcessRecord | null,
                    "stage": "setup" | "agent"}    replaced in one step at each stage
    setup.log      all output of the setup command
    made-by-setup.json    {name: str}    with start_at: the files that git neither tracks nor
                   ignores just before the agent begins, as isolation.untracked gives them
    setup.json     {"exit_code": int | null, "error": str | null}    how setup ended. Not
                   written if it was stopped
    output.jsonl   the agent's stdout
    errors.log     the agent's stderr
    descendants.json    [ProcessRecord]: the running program and what it started, new ones
                    within SAVE_SECONDS, for processes.stop_leftovers
    result.json    {"stage": "setup" | "agent", "exit_code": int | null, "stopped": bool,
                    "error": str | null, "finished_at": float}    written once, in one step

A ProcessRecord is {"pid": int, "started_at": float}. "agent" is the program that is
running now, so in the setup stage it is the setup command. SIGTERM stops the attempt.

Setup runs outside the sandbox. With start_at, it runs only while the copy is at the workspace's
base_commit, which the person started from or agreed to. The commit to bring it to can hold the
work of agents, which nobody has reviewed. So the copy is brought there after setup, also after
one that failed or if there is none, and never after one that was stopped. If that fails, or the
copy is not as it has to be for setup, no agent starts, and the stage of that error is "setup".

A setup that fails does not end the attempt: the agent goes on, and is told. A setup that is
stopped, also by attemptfiles.ENDING_SIGNALS that did not reach the supervisor, or that leaves something
running that cannot be stopped, does end it.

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

from retep import attemptfiles, isolation, processes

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
        start_at = launch.get("start_at")
        is_ready = True
        if launch["setup"] is not None:
            result = Result("setup")
            is_ready = _may_set_up(start_at, result) and _set_up(attempt_folder, launch, result)
        if is_ready and start_at is not None:
            result = Result("setup")
            is_ready = _bring(attempt_folder, start_at, result)
        if is_ready:
            result = Result("agent")
            _run_program(attempt_folder, launch, result)
            not_started = result.stopped and result.exit_code is None and result.error is None
            if (launch["setup"] is not None or start_at is not None) and not_started:
                # As the agent's, this stop would keep setup from ever running again.
                result.stage = "setup"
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


def _may_set_up(start_at: dict | None, result: Result) -> bool:
    """Make sure that a copy of a team is still at the commit that setup is allowed for."""
    if start_at is None:
        return True
    workspace = isolation.from_text(start_at["workspace"])
    try:
        isolation.check_at_base(workspace)
    except isolation.IsolationError as error:
        result.error = (
            f"{attemptfiles.NOT_STARTED}the copy at {workspace.path} is not as setup needs it. {error}"
        )
        return False
    return True


def _bring(attempt_folder: Path, start_at: dict, result: Result) -> bool:
    """Bring the copy to where the agent is to start. Return whether it may.

    Setup has ended with all it started, so whatever changed in the copy since it was looked at
    is setup's.
    """
    if _stop_requested():
        result.stopped = True
        return False
    workspace = isolation.from_text(start_at["workspace"])
    try:
        isolation.bring_after_setup(workspace, start_at["commit"], attempt_folder)
        made = isolation.untracked(workspace)
        processes.write_json(attempt_folder / attemptfiles.MADE_BY_SETUP, made)
    except (isolation.IsolationError, OSError) as error:
        result.error = (
            f"{attemptfiles.NOT_STARTED}the copy at {workspace.path} could not be brought"
            f" to the work it starts from. {error}"
        )
        return False
    return True


def _set_up(attempt_folder: Path, launch: dict, result: Result) -> bool:
    """Run the setup command and note how it ended. Return whether the agent is to start."""
    is_gone = _run_program(attempt_folder, launch, result)
    if _stop_requested():
        result.stopped = True
    elif result.exit_code is not None:
        # This may read the whole log, which can be large.
        ended_from_outside = attemptfiles.setup_end(result.exit_code, attempt_folder / "setup.log")[0]
        if ended_from_outside or _stop_requested():
            result.stopped = True
    if result.stopped:
        return False
    failed = result.exit_code != 0 or result.error is not None
    try:
        ended = {"exit_code": result.exit_code, "error": result.error}
        processes.write_json(attempt_folder / "setup.json", ended)
    except OSError:
        # A full disk must not end a job whose setup worked.
        if failed:
            raise
    if failed and is_gone:
        failure = attemptfiles.setup_failure(attempt_folder)
        told = attemptfiles.SETUP_TOLD.format(cause=failure)
        with (attempt_folder / "prompt.txt").open("a", encoding="utf-8") as prompt:
            prompt.write("\n\n" + told)
    return is_gone


def _run_program(attempt_folder: Path, launch: dict, result: Result) -> bool:
    """Run the program of result.stage to its end, and note in result how it went.

    Return whether nothing of it is left running.
    """
    if _stop_requested():
        result.stopped = True
        return True
    try:
        process = _start(attempt_folder, launch, result.stage)
    except (OSError, subprocess.SubprocessError) as error:
        result.error = f"The {result.stage} command could not start: {error}"
        return True
    record = processes.identify(process.pid)
    family = processes.Family([record], tuple(SIGNALS), str(attempt_folder.resolve()))
    try:
        try:
            result.stopped = _wait(process.pid, family, attempt_folder)
        finally:
            is_gone = family.stop(GRACE_SECONDS)
            processes.save_descendants(family, attempt_folder)
    finally:
        family.close()
    if not is_gone:
        result.error = f"Not everything the {result.stage} command started could be stopped."
    try:
        result.exit_code = process.wait(1)
    except subprocess.TimeoutExpired:
        result.error = f"The {result.stage} command could not be stopped."
        is_gone = False
    return is_gone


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
                if processes.save_descendants(family, attempt_folder):
                    saved = dict(family.known)
                next_save = time.monotonic() + SAVE_SECONDS
            else:
                wake = min(next_check, next_save)
        family.follow(max(0, wake - time.monotonic()))


def _stop_requested() -> bool:
    return signal.SIGTERM in signal.sigpending()


def _do_nothing(number, frame) -> None:
    pass


if __name__ == "__main__":
    main()
