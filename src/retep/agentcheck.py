"""Says how each coding agent stands: there, new enough and signed in.

The agents are asked by their own status commands. Claude Code's answer also holds an address and
an organisation, so what a program answers is never shown, stored or logged.
"""

import json
import logging
import os
import subprocess
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from retep import claude_cli, codex_cli, launchd, processes, render
from retep.agents.base import base_environment

log = logging.getLogger(__name__)

SIGN_IN = {"codex": ["codex", "login"], "claude": ["claude", "auth", "login"]}
INSTALL = {
    "codex": "https://learn.chatgpt.com/docs/codex/cli",
    "claude": "https://code.claude.com/docs/en/setup",
}
# With one of these, an agent keeps its sign-in in another folder, where jobs do not look.
ELSEWHERE = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR"}
# For somebody who has only Claude Code.
CODEX_ONLY = (
    "These need Codex: ask, status --explain, work, harvest, todo auto mail and granola,"
    " phone jobs, and projects without a repository."
)
# For everything that one agent is asked, with the ending of what still runs.
SECONDS = 15
# Between asking a program to end and killing it.
GRACE_SECONDS = 0.5
# Of SECONDS, what is kept for ending: the grace, processes.KILL_SECONDS and a look at the end.
ENDING_SECONDS = 4
# A real answer is far shorter. The rest is read and dropped, so that the program can go on.
MOST_BYTES = 100_000
READ_BYTES = 65_536


@dataclass(frozen=True)
class Standing:
    """How one agent stands. detail is one line for the person, without any account's name.

    state is "ready", "unknown" (it is there, but gave no answer that Retep can read),
    "signed_out", "too_old" or "missing". The setup also has "unfound", for one that is usable
    here, but that the daemon does not find.
    """

    name: str
    state: str
    detail: str


def check(name: str) -> Standing:
    """Ask one agent, "codex" or "claude", how it stands."""
    return _check(name, threading.Event())


def check_all() -> list[Standing]:
    """Ask Codex and Claude Code at the same time, and return them in this order."""
    stop = threading.Event()
    with ThreadPoolExecutor(len(SIGN_IN), "agentcheck") as pool:
        asked = []
        for name in SIGN_IN:
            asked.append(pool.submit(_check, name, stop))
        try:
            return _results(asked)
        except BaseException:
            # Such as Ctrl-C, which reaches neither the programs nor the threads that wait for them.
            stop.set()
            raise


def sign_in_command(name: str) -> list[str]:
    """Return the command that signs the person in where jobs look, and so this check."""
    command = list(SIGN_IN[name])
    if os.environ.get(ELSEWHERE[name]):
        return ["env", "-u", ELSEWHERE[name], *command]
    return command


def is_usable(standing: Standing) -> bool:
    """Say whether an agent can be given work, as far as Retep knows."""
    return standing.state in ("ready", "unknown")


def unfound(standings: list[Standing], health: dict) -> dict[str, str | None]:
    """Return the agents that are here and whose jobs the daemon refuses, because it does not find them.

    health is what GET /health answered. With each is the path of an older one that the daemon
    finds instead, or None. A daemon from before may not say what it finds, or where.
    """
    names = {}
    for standing in standings:
        if standing.state == "missing":
            continue
        if health.get("agents", {}).get(standing.name) is False:
            names[standing.name] = None
        elif standing.name == "claude" and standing.state != "too_old":
            program = health.get("programs", {}).get("claude")
            if program is not None and _is_older_claude(program):
                names["claude"] = program
    return names


def _is_older_claude(program: str) -> bool:
    """Say whether the daemon's Claude Code is another one than this process finds, and too old."""
    if program == str(claude_cli.find_claude()):
        return False
    limit = time.monotonic() + SECONDS - ENDING_SECONDS

    def read_version(command: list[str]) -> str:
        return _ask(command, limit, threading.Event())[1]

    # One that does not say its version may be fine, so it does not count.
    return claude_cli.version_problem(Path(program), read_version) not in (None, claude_cli.NO_VERSION)


def unfound_advice(name: str, older: str | None = None) -> str:
    """Return one line about an agent of unfound, with what helps."""
    # The service has the PATH of its definition, any other daemon that of its shell.
    if launchd.installed_label() is None:
        advice = "Run: retep daemon restart"
    else:
        # Installing again does not help while it leaves out the agent's folder.
        advice = launchd.left_out(name, exactly=older is not None) or "Run: retep daemon install"
    what = f"does not find {name}" if older is None else f"finds an older {name}, {older}, which is too old"
    return render.clean(f"Retep's background service {what}. {advice}")


def _results(asked: list[Future]) -> list[Standing]:
    standings = []
    for future in asked:
        standings.append(future.result())
    return standings


def _check(name: str, stop: threading.Event) -> Standing:
    """Return how the agent stands. When stop is set, what was started is ended at once."""
    if name == "codex":
        program = codex_cli.find_codex()
    elif name == "claude":
        program = claude_cli.find_claude()
    else:
        raise ValueError(f"There is no agent named {name}.")
    if program is None:
        return Standing(name, "missing", f"not installed; see {INSTALL[name]}")

    limit = time.monotonic() + SECONDS - ENDING_SECONDS
    if name == "codex":
        state = _codex_state(program, limit, stop)
    else:

        def read_version(command: list[str]) -> str:
            return _ask(command, limit, stop)[1]

        problem = claude_cli.version_problem(program, read_version)
        if problem == claude_cli.NO_VERSION:
            state = "unknown"
        elif problem is not None:
            return Standing(name, "too_old", render.clean(problem))
        else:
            state = _claude_state(program, limit, stop)

    if state == "ready":
        detail = f"signed in; {program}"
    elif state == "signed_out":
        detail = f"not signed in; run: {' '.join(sign_in_command(name))}"
    else:
        detail = f"could not check whether it is signed in; {program}"
    return Standing(name, state, render.clean(detail))


def _codex_state(program: Path, limit: float, stop: threading.Event) -> str:
    # It answers on stderr.
    command = [str(program), "login", "status"]
    code, answer = _ask(command, limit, stop, errors=subprocess.STDOUT)
    if code == 0:
        return "ready"
    if code == 1 and "not logged in" in answer.lower():
        return "signed_out"
    return "unknown"


def _claude_state(program: Path, limit: float, stop: threading.Event) -> str:
    # The exit code says less than the answer, so only the answer counts.
    answer = _ask([str(program), "auth", "status"], limit, stop)[1]
    try:
        signed_in = json.loads(answer)["loggedIn"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return "unknown"
    if signed_in is True:
        return "ready"
    if signed_in is False:
        return "signed_out"
    return "unknown"


def _ask(
    command: list[str], limit: float, stop: threading.Event, errors: int = subprocess.DEVNULL
) -> tuple[int | None, str]:
    """Run a command to its end or the limit, and end all it started.

    Return its exit code and what it printed, or None and nothing if it did not end by itself.
    """
    nothing = (None, "")
    if stop.is_set() or time.monotonic() >= limit:
        return nothing
    try:
        # An empty folder, because a project can have settings that run programs.
        with tempfile.TemporaryDirectory(prefix="retep-check-", ignore_cleanup_errors=True) as name:
            folder = Path(name).resolve()
            # As a job has it. What a running session of an agent sets is not in there.
            environment = base_environment()
            environment["DISABLE_AUTOUPDATER"] = "1"
            # So that processes.Family knows what belongs to this check. Unlike a setup check's, the
            # folder has no processes.SANDBOX_MARK: that is for the sandbox of a job's agent, and
            # there is none here. macOS lets no program read a mark that is not there, so nobody's
            # sandboxed program is taken for one of these.
            environment[processes.MARKER] = str(folder)
            process = subprocess.Popen(
                command,
                env=environment,
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=errors,
                start_new_session=True,
            )
            with process.stdout:
                return _follow(process, str(folder), limit, stop)
    except (OSError, subprocess.SubprocessError):
        return nothing


def _follow(
    process: subprocess.Popen, marker: str, limit: float, stop: threading.Event
) -> tuple[int | None, str]:
    """Wait for the program itself, not for the end of its output, which a child can keep open."""
    family = processes.Family([processes.identify(process.pid)], marker=marker)
    try:
        output = process.stdout.fileno()
        os.set_blocking(output, False)
        answer = bytearray()
        has_ended = False
        while not has_ended and not stop.is_set() and time.monotonic() < limit:
            # WNOWAIT keeps the ended program's ID reserved while the rest is being stopped.
            ended = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            has_ended = ended is not None
            # Read after that look, so nothing it printed before its end is missed.
            is_empty = _read(output, answer)
            if is_empty and not has_ended:
                family.follow(processes.POLL_SECONDS)
    finally:
        try:
            if not family.stop(GRACE_SECONDS):
                log.warning("something that %s started for a check could not be ended", process.args[0])
        finally:
            family.close()
    code = process.wait(1)
    if not has_ended:
        return None, ""
    return code, answer.decode("utf-8", "replace")


def _read(output: int, answer: bytearray) -> bool:
    """Add what is there to the answer. Return whether that was all, for now.

    At most a pipe's worth is read at once, because a child can print without end.
    """
    try:
        piece = os.read(output, READ_BYTES)
    except BlockingIOError:
        return True
    answer.extend(piece[: MOST_BYTES - len(answer)])
    return len(piece) < READ_BYTES
