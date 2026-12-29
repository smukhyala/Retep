"""The files and processes of one attempt, and how it ended.

paths.attempt_folder lists the files, and supervisor describes those it writes.
"""

import json
import logging
import os
import re
import signal
import time
import traceback
from pathlib import Path

from retep import paths, processes
from retep.agents import base
from retep.models import Attempt, Report
from retep.planlimit import UsedUp
from retep.processes import ProcessRecord
from retep.redact import redact

log = logging.getLogger(__name__)

STOP_SECONDS = 10.0  # longer than a supervisor needs to stop its agent and record that
LATE_SECONDS = 1.0  # for a supervisor that was started just before Retep itself ended
MAX_LINE = 300  # characters of an error
LAST_BYTES = 256 * 1024  # of an attempt's events: more than the longest one can take
# The person asked for the attempt to end. Without this file, an attempt that was ended from
# outside, as when the Mac shuts down, is interrupted and can be resumed.
STOP_MARK = "stop-requested"
# The same, but Retep asked for it, because the job had used all the tokens that it may.
LIMIT_MARK = "limit-reached"
# What went wrong, where Retep alone knows it. /watch gives these out as Retep's own words.
LOST = "Retep lost this attempt before it ended."
ENDED_OUTSIDE = "Something other than Retep ended this attempt."
SETUP_ERROR = "The setup command failed"
# How an error begins that is about the copy of a team's agent, and not about its setup command.
NOT_STARTED = "No agent was started: "
# In a team: what setup had made when the agent began, as isolation.untracked gives it.
MADE_BY_SETUP = "made-by-setup.json"
# A setup ended by one of these was ended from outside, as when the Mac shuts down. A shell
# reports a program of its own that was ended so as 128 and the signal's number.
ENDING_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
# A line of a log that states an error. ADVICE starts a line that only says what may help.
STATES_ERROR = re.compile(r"(?i:\b(error|fatal|failed|not found|no such|denied)\b)|^[\w.]+(Error|Exception):")
ADVICE = ("hint:", "help:")
# Lines that close a log and name no cause: of npm, make and compilers.
NAMES_NOTHING = re.compile(r"(?i:complete log of this run)|\*\*\* \[.*\] Error \d+|^\d+ errors? generated")
# npm starts every line of a failure with this, so it says nothing about a line. After it, a
# code such as ERESOLVE states the error.
NPM_PREFIX = re.compile(r"^npm (error|ERR!) *")
NPM_CODE = re.compile(r"E[A-Z]{3,}\b")
WITHOUT_SETUP = """You have no way to repair that from here. Do what can be done without it.
Do not say that something was tested if it could not be. Name in your report what could not be checked."""
# What an agent is told whose job goes on without setup.
SETUP_TOLD = """The setup command failed, so installed packages may be missing: {cause}
""" + WITHOUT_SETUP
LEFT_OUT_TOLD = """The setup command was not run, so installed packages may be missing: {cause}
""" + WITHOUT_SETUP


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
    return _whole_events(content)


def read_last_events(folder: Path, size: int = LAST_BYTES) -> list[dict]:
    """Return the events in the last size bytes of what read_events reads."""
    try:
        with open(folder / "events.jsonl", "rb") as handle:
            start = handle.seek(0, os.SEEK_END) - size
            if start <= 0:
                handle.seek(0)
                content = handle.read()
            else:
                # From one byte before, to see whether a line begins just there.
                handle.seek(start - 1)
                content = handle.read().partition(b"\n")[2]
    except FileNotFoundError:
        return []
    return _whole_events(content)


def _whole_events(content: bytes) -> list[dict]:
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


def cause(output: Path) -> str | None:
    """Return the line of a log that names the error, or else its last line. Fit to show."""
    try:
        content = output.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None
    last = None
    error = None
    closing = None
    # Redacted as a whole, because a private key takes several lines.
    for line in redact(content).splitlines():
        line = line.strip()
        if not line:
            continue
        if NAMES_NOTHING.search(line):
            closing = line
            continue
        last = line
        said, is_npm = NPM_PREFIX.subn("", line)
        states_error = STATES_ERROR.search(said) or (is_npm and NPM_CODE.match(said))
        if states_error and not line.lower().startswith(ADVICE):
            error = line
    found = error or last or closing
    if found is None:
        return None
    return found[:MAX_LINE]


def setup_end(exit_code: int, output: Path) -> tuple[bool, str | None]:
    """Say whether a setup was ended from outside, and if not, why it failed, or None.

    output is its log. One that was ended from outside says nothing about the command.
    """
    for number in ENDING_SIGNALS:
        if exit_code in (-number, 128 + number):
            return True, None
    if exit_code == 0:
        return False, None
    found = cause(output)
    if found is None:
        found = f"it ended with exit code {exit_code} and no output"
    return False, found


def setup_ended(folder: Path) -> bool:
    """Say whether the setup of an attempt ran to its own end, whatever that was."""
    ended = read_json(folder / "setup.json")
    return ended is not None and ended["exit_code"] is not None


def setup_failure(folder: Path) -> str | None:
    """Return why the setup of an attempt failed, or None if it had none or it succeeded."""
    ended = read_json(folder / "setup.json")
    if ended is None:
        return None
    if ended["error"] is not None:
        return one_line(ended["error"])
    return setup_end(ended["exit_code"], folder / "setup.log")[1]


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


def ask_to_end(folder: Path, supervisor: ProcessRecord | None) -> bool:
    """Tell the attempt's supervisor to end it, without waiting. Return whether it was alive.

    It needs less than STOP_SECONDS for that, also if the agent ignores it.
    """
    if supervisor is None:
        supervisor = _known_processes(folder)[0]
    return supervisor is not None and processes.ask_to_end(supervisor)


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
    output = folder / "output.jsonl"
    if not output.exists():
        return None
    try:
        return base.get_agent(attempt.agent).used_up(output)
    except Exception:
        log.exception("why job %s failed could not be read", attempt.job_id)
        return None


def plans_used_up(attempts: list[Attempt]) -> dict[str, float | None]:
    """Return the agents whose plan these attempts found used up, and when each plan resets.

    That is None if the agent did not say it. What an agent found last counts, also then.
    """
    found = {}
    for attempt in sorted(attempts, key=_ended_at):
        folder = paths.attempt_folder(attempt.job_id, attempt.number)
        if read_report(attempt, folder) is not None:
            continue
        used_up = read_used_up(attempt, folder)
        if used_up is None:
            continue
        found[attempt.agent] = used_up.resets_at
    return found


def _ended_at(attempt: Attempt) -> float:
    return attempt.started_at if attempt.finished_at is None else attempt.finished_at


def outcome(
    folder: Path,
    result: dict | None,
    report: Report | None,
    stop_requested: bool = False,
    said: str | None = None,
) -> tuple[str, str | None, bool]:
    """Return the job's state after an attempt, what went wrong, and whose words that is.

    The last is whether what went wrong surely holds nothing that the agent or its maker said.

    stop_requested stands for STOP_MARK where that is not there, and for LIMIT_MARK. said is what the
    agent itself gave as the reason that there is no report.
    """
    if stop_requested or (folder / STOP_MARK).exists():
        # An agent may still have finished first, and then its report counts.
        if result is None or result["stopped"] or report is None:
            return "cancelled", None, True
    if result is None:
        return "interrupted", LOST, True
    if result["stopped"]:
        return "interrupted", ENDED_OUTSIDE, True
    if result["stage"] == "setup":
        if result["error"] is not None and result["error"].startswith(NOT_STARTED):
            return "failed", one_line(result["error"]), True
        if result["error"] is None:
            result = {**result, "error": cause(folder / "setup.log")}
        return "failed", _failure(SETUP_ERROR, result, folder / "setup.log"), True
    if report is None:
        reason = "The agent ended without a valid report"
        is_own = result["error"] is not None
        if said and not is_own:
            # Its error output may hold only a remark that has nothing to do with it.
            result = {**result, "error": said}
        errors = folder / "errors.log"
        error = _failure(reason, result, errors)
        if error == _failure(reason, {**result, "error": ""}, errors):
            is_own = True  # Nothing was found to add to the reason and the exit code.
        return "failed", error, is_own
    if report.outcome == "done":
        return "succeeded", None, True
    if report.outcome == "needs_approval":
        return "needs_approval", None, True
    return "failed", one_line(report.reason or report.summary), False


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


def where(error: BaseException) -> str:
    """Return the kind of an error and where it was raised, which is all that the log gets of it.

    Its words can name files that an agent made, or hold what one wrote.
    """
    lines = []
    while error is not None:
        lines.append(type(error).__name__)
        for frame in traceback.extract_tb(error.__traceback__):
            lines.append(f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}')
        error = error.__cause__
    return "\n".join(lines)


def one_line(text: str) -> str:
    """Return the first line of a text, fit to show."""
    lines = redact(text).strip().splitlines()
    if not lines:
        return "unknown error"
    return lines[0][:MAX_LINE]
