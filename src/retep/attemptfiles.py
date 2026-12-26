"""The files and processes of one attempt, and how it ended.

paths.attempt_folder lists the files, and supervisor describes those it writes.
"""

import json
import logging
import os
import time
from pathlib import Path

from retep import processes
from retep.agents import base
from retep.models import Attempt, Report
from retep.planlimit import UsedUp
from retep.processes import ProcessRecord
from retep.redact import redact

log = logging.getLogger(__name__)

STOP_SECONDS = 10.0  # longer than a supervisor needs to stop its agent and record that
LATE_SECONDS = 1.0  # for a supervisor that was started just before Retep itself ended
MAX_LINE = 300  # characters of an error
# The person asked for the attempt to end. Without this file, an attempt that was ended from
# outside, as when the Mac shuts down, is interrupted and can be resumed.
STOP_MARK = "stop-requested"


def read_json(file: Path) -> dict | None:
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def read_events(folder: Path) -> list[dict]:
    """Return the events of an attempt as they were stored, without an unfinished last one."""
    try:
        content = (folder / "events.jsonl").read_bytes()
    except FileNotFoundError:
        return []
    result = []
    # Not splitlines, which would hide whether the last line is complete.
    for line in content.split(b"\n")[:-1]:
        result.append(json.loads(line))
    return result


def drop_unfinished_line(file: Path) -> None:
    """Remove what a write that was cut off left at the end of a file."""
    try:
        content = file.read_bytes()
    except FileNotFoundError:
        return
    if content and not content.endswith(b"\n"):
        os.truncate(file, content.rfind(b"\n") + 1)


def _processes(folder: Path) -> tuple[ProcessRecord | None, ProcessRecord | None]:
    """Return the supervisor and the running program that process.json names."""
    state = read_json(folder / "process.json")
    if state is None:
        return None, None
    program = None
    if state["agent"] is not None:
        program = ProcessRecord(**state["agent"])
    return ProcessRecord(**state["supervisor"]), program


def is_followed(folder: Path, supervisor: ProcessRecord | None) -> bool:
    """Say whether the attempt's supervisor is alive."""
    if supervisor is None:
        supervisor = _processes(folder)[0]
    return supervisor is not None and processes.is_alive(supervisor)


def prevent_late_start(folder: Path) -> bool:
    """Keep a supervisor nobody has heard of from starting the agent.

    Returns whether it turns out to have started before that.
    """
    process = folder / "process.json"
    launch = folder / "launch.json"
    if process.exists() or not launch.exists():
        return False
    launch.unlink()
    end = time.monotonic() + LATE_SECONDS
    while time.monotonic() < end:
        if process.exists():
            return True
        time.sleep(0.05)
    return False


def _known_processes(folder: Path) -> tuple[ProcessRecord | None, ProcessRecord | None]:
    """Like _processes, for when a damaged file must not keep the rest from being stopped."""
    try:
        return _processes(folder)
    except (ValueError, KeyError, TypeError):
        log.exception("%s cannot be read", folder / "process.json")
        return None, None


def is_running(folder: Path) -> bool:
    """Say whether any process that was recorded for an attempt is alive."""
    records = processes.descendants(folder)
    for record in _known_processes(folder):
        if record is not None:
            records.append(record)
    for record in records:
        if processes.is_alive(record):
            return True
    return False


def reached_agent(attempt: Attempt, folder: Path) -> bool:
    """Say whether an attempt came past its setup, so that an agent may have worked."""
    if attempt.session_id is not None or (folder / "output.jsonl").exists():
        return True
    for name in ["process.json", "result.json"]:
        try:
            state = read_json(folder / name)
        except ValueError:
            return True  # Nothing says that it did not.
        if state is not None and state["stage"] == "agent":
            return True
    return False


def lost_session(attempt: Attempt, folder: Path) -> bool:
    """Say whether an attempt was to continue a session that its agent could not open.

    Such an agent ends by itself, without a word from the session.
    """
    result = read_json(folder / "result.json")
    if result is None or result["stopped"] or result["stage"] != "agent":
        return False
    if result["exit_code"] is None:
        return False  # The agent did not even start.
    agent = base.get_agent(attempt.agent)
    try:
        with open(folder / "output.jsonl", encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if agent.session_id(line) is not None or agent.read_line(line):
                    return False
    except FileNotFoundError:
        return False
    return True


def end_processes(folder: Path, supervisor: ProcessRecord | None) -> bool:
    """Stop whatever still runs of an attempt. Return whether all of it is gone.

    stop_tree is also called for a process that has ended, because it may have left others. A
    killed supervisor cannot stop those in sessions of their own, but it noted them.
    """
    all_gone = True
    if supervisor is None:
        supervisor = _known_processes(folder)[0]
    if supervisor is not None and not processes.stop_tree(supervisor, STOP_SECONDS):
        all_gone = False
    program = _known_processes(folder)[1]
    if program is not None and not processes.stop_tree(program):
        all_gone = False
    if not processes.stop_leftovers(folder):
        all_gone = False
    return all_gone


def read_report(attempt: Attempt, folder: Path) -> Report | None:
    """Return the agent's final report, or None without a valid one."""
    output = folder / "output.jsonl"
    if not output.exists():
        return None
    try:
        return base.get_agent(attempt.agent).report(output)
    except Exception:
        log.exception("the report of job %s could not be read", attempt.job_id)
        return None


def read_failure(attempt: Attempt, folder: Path) -> str | None:
    """Return why the agent gave up, if it said so."""
    try:
        return base.get_agent(attempt.agent).failure(folder / "output.jsonl")
    except Exception:
        log.exception("the failure of job %s could not be read", attempt.job_id)
        return None


def read_used_up(attempt: Attempt, folder: Path) -> UsedUp | None:
    """Return what the agent said of its plan, if it gave up because that is used up."""
    try:
        return base.get_agent(attempt.agent).used_up(folder / "output.jsonl")
    except Exception:
        log.exception("why job %s failed could not be read", attempt.job_id)
        return None


def outcome(
    folder: Path,
    result: dict | None,
    report: Report | None,
    stop_requested: bool = False,
    said: str | None = None,
) -> tuple[str, str | None]:
    """Return the job's state after an attempt, and what went wrong.

    stop_requested stands for STOP_MARK where that could not be written. said is what the
    agent itself gave as the reason that there is no report.
    """
    if stop_requested or (folder / STOP_MARK).exists():
        # An agent may still have finished first, and then its report counts.
        if result is None or result["stopped"] or report is None:
            return "cancelled", None
    if result is None:
        return "interrupted", "Retep lost this attempt before it ended."
    if result["stopped"]:
        return "interrupted", "Something other than Retep ended this attempt."
    if result["stage"] == "setup":
        return "failed", _failure("The setup command failed", result, folder / "setup.log")
    if report is None:
        reason = "The agent ended without a valid report"
        if said and result["error"] is None:
            # Its error output may hold only a remark that has nothing to do with it.
            result = {**result, "error": said}
        return "failed", _failure(reason, result, folder / "errors.log")
    if report.outcome == "done":
        return "succeeded", None
    if report.outcome == "needs_approval":
        return "needs_approval", None
    return "failed", one_line(report.reason or report.summary)


def _failure(text: str, result: dict, output: Path) -> str:
    """Add the exit code, and the error or the last line of output, to a sentence."""
    if result["exit_code"] is not None:
        text = f"{text} (exit code {result['exit_code']})"
    detail = result["error"]
    if detail is None and output.exists():
        lines = output.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        if lines:
            detail = lines[-1]
    if detail:
        text = f"{text}: {detail}"
    return one_line(text)


def one_line(text: str) -> str:
    """Return the first line of a text, fit to show."""
    lines = redact(text).strip().splitlines()
    if not lines:
        return "unknown error"
    return lines[0][:MAX_LINE]
