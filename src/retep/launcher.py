"""Starts and stops the daemon, so that nobody has to keep a terminal open for it.

A daemon started here is no login service: it belongs to no terminal and runs until it is
stopped or the Mac restarts. The next command then starts another. launchd holds the login
service, and where that is installed, it is the one that is started.

Jobs are not affected: they outlive the daemon, and the next one follows them again.
"""

import fcntl
import hashlib
import os
import signal
import socket
import subprocess
import sys
import time
from functools import cache
from pathlib import Path

from retep import client, config, launchd, paths, processes

START_SECONDS = 30
STOP_SECONDS = 30
# What a daemon says last when another one was quicker.
ALREADY_RUNNING = "The Retep daemon is already running."
POLL_SECONDS = 0.05
# Set to anything, no command starts the daemon by itself.
OFF_SWITCH = "RETEP_NO_AUTOSTART"
# These describe the shell or agent session a command was typed in, not this person's setup.
SESSION_VARIABLES = ("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_PID", "CODEX_COMPANION_", "VIRTUAL_ENV")


class NotSetUp(Exception):
    """There are no settings yet, and the daemon cannot run without."""


class LaunchFailed(Exception):
    """The daemon did not start or stop. The message is one line to show."""


class OtherVersion(Exception):
    """The daemon that runs is not of this version. The message is one line to show."""

    def __init__(self):
        super().__init__(
            "Nothing was done: the background service runs another version of Retep. Run: retep daemon restart."
            " Running jobs go on. If you did that already, leave this window's Retep with /quit and open it again."
        )


def ensure_running(quietly: bool = False) -> None:
    """Start the daemon in the background unless one is listening, and wait until it is."""
    if os.environ.get(OFF_SWITCH) or is_running():
        return
    start(quietly)


def is_running() -> bool:
    """Say whether a daemon is listening, without creating Retep's folder."""
    path = paths.location() / "retep.sock"
    return path.exists() and listens(path)


def listens(path: Path) -> bool:
    """Say whether something is listening on a socket."""
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(1)
    try:
        probe.connect(str(path))
    except (ConnectionRefusedError, FileNotFoundError):
        return False
    except TimeoutError:
        return True
    finally:
        probe.close()
    return True


def check_path() -> None:
    """Raise LaunchFailed if the daemon's socket would have too long a path."""
    problem = paths.socket_problem()
    if problem is not None:
        raise LaunchFailed(problem)


def check_can_start() -> None:
    """Raise unless this process may start a daemon and there are settings for it."""
    check_path()
    if os.environ.get(processes.MARKER):
        # It would belong to that job, and end with it.
        raise LaunchFailed("A job cannot start Retep's daemon.")
    if config.load() is None:
        raise NotSetUp("Retep is not set up yet. Run: retep init")


def start(quietly: bool = False) -> None:
    """Start the daemon and return once it listens."""
    check_can_start()
    if not quietly:
        print("Starting Retep in the background.", file=sys.stderr, flush=True)
    log = paths.home() / "daemon.log"
    end = time.monotonic() + START_SECONDS
    try:
        if launchd.kick():
            _wait_until_running(end)
        else:
            _start_process(log, end)
    except (OSError, launchd.LaunchdError) as error:
        raise LaunchFailed(f"The daemon could not be started: {error}") from error
    if not is_running():
        raise LaunchFailed(f"The daemon did not start in time. See {log}")


def _start_process(log: Path, end: float) -> None:
    """Start the daemon as a process of its own, and return once it listens or time is up."""
    while time.monotonic() < end and not is_running():
        if _is_held():
            # An earlier daemon is still cleaning up, or another command has just started one.
            time.sleep(POLL_SECONDS)
            continue
        with log.open("ab") as output:
            before = os.fstat(output.fileno()).st_size
            process = subprocess.Popen(
                [str(launchd.program()), "daemon", "run"],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                cwd=paths.home(),
                env=_environment(),
                # Closing the terminal, or Ctrl-C in it, must not reach the daemon.
                start_new_session=True,
            )
        while time.monotonic() < end and process.poll() is None:
            if is_running():
                return
            time.sleep(POLL_SECONDS)
        if time.monotonic() < end and not is_running():
            reason = _last_line(log, before)
            if reason != ALREADY_RUNNING:
                raise LaunchFailed(f"The daemon did not start: {reason}")


def _wait_until_running(end: float) -> None:
    while time.monotonic() < end and not is_running():
        time.sleep(POLL_SECONDS)


def stop() -> bool:
    """End the daemon and wait until it has cleaned up. Return False if none was running."""
    found = False
    stopped = None
    end = time.monotonic() + STOP_SECONDS
    while time.monotonic() < end:
        if not _is_held():
            return found
        found = True
        # One that is starting does not listen yet, and one that is ending no longer does.
        pid = _pid()
        if stopped is None and pid is not None:
            stopped = pid
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        elif pid is not None and pid != stopped:
            # The login service has started the next one.
            return True
        time.sleep(POLL_SECONDS)
    raise LaunchFailed("The daemon did not stop in time.")


def restart(quietly: bool = False) -> None:
    """End the daemon, if one runs, and start one with what this process has on its PATH."""
    # While the old one still runs.
    check_can_start()
    stop()
    # The login service may have started the next one already.
    if not is_running():
        start(quietly)


def _pid() -> int | None:
    """Return the process ID of the daemon that answers, or None."""
    if not is_running():
        return None
    try:
        return client.Client().get("/health")["pid"]
    except (client.DaemonUnavailable, client.RequestFailed):
        return None


def _is_held() -> bool:
    """Say whether a daemon holds its lock, which it does from its start until it has ended."""
    try:
        with open(paths.location() / "daemon.lock", "r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def code_version() -> str:
    """Identify the code of this copy of Retep, to notice a daemon that runs older code."""
    digest = hashlib.sha256()
    folder = Path(__file__).parent
    for file in sorted(folder.rglob("*.py")):
        digest.update(str(file.relative_to(folder)).encode() + b"\0")
        digest.update(file.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


@cache
def own_version() -> str:
    """Return the code_version this process began with. An update changes the files, not the process."""
    return code_version()


def check_version() -> None:
    """Raise OtherVersion if a daemon runs that is not of this process's version.

    It would leave out what it does not know, such as the model for a job, without a word.
    """
    own = own_version()
    if is_running() and client.Client().get("/health").get("code") != own:
        raise OtherVersion()


def _environment() -> dict[str, str]:
    environment = {}
    for name, value in os.environ.items():
        if not name.startswith(SESSION_VARIABLES):
            environment[name] = value
    if environment.get("RETEP_HOME"):
        # The daemon starts in another folder, so a relative one must not stay relative.
        environment["RETEP_HOME"] = str(paths.location().resolve())
    return environment


def _last_line(log: Path, before: int) -> str:
    """Return the last line written to the log since it had the given size."""
    with log.open("rb") as file:
        file.seek(before)
        lines = file.read().decode("utf-8", errors="replace").strip().splitlines()
    if not lines:
        return f"it said nothing. See {log}"
    return lines[-1]
