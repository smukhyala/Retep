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
from pathlib import Path

from retep import client, config, launchd, paths

START_SECONDS = 30
STOP_SECONDS = 30
# How long another daemon, started at the same moment, gets to open its socket.
OTHER_SECONDS = 5
POLL_SECONDS = 0.05
# Set to anything, no command starts the daemon by itself.
OFF_SWITCH = "RETEP_NO_AUTOSTART"
# These describe the shell or agent session a command was typed in, not this person's setup.
SESSION_VARIABLES = ("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_PID", "CODEX_COMPANION_", "VIRTUAL_ENV")


class NotSetUp(Exception):
    """There are no settings yet, and the daemon cannot run without."""


class LaunchFailed(Exception):
    """The daemon did not start or stop. The message is one line to show."""


def ensure_running() -> None:
    """Start the daemon in the background unless one is listening, and wait until it is."""
    if os.environ.get(OFF_SWITCH) or is_running():
        return
    start()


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


def start() -> None:
    """Start the daemon and return once it listens."""
    if config.load() is None:
        raise NotSetUp("Retep is not set up yet. Run: retep init")
    print("Starting Retep in the background.", file=sys.stderr, flush=True)
    log = paths.home() / "daemon.log"
    end = time.monotonic() + START_SECONDS
    if launchd.kick():
        while time.monotonic() < end:
            if is_running():
                return
            time.sleep(POLL_SECONDS)
        raise LaunchFailed(f"The login service did not start in time. See {log}")

    with log.open("ab") as output:
        # Append mode reports position 0 until the first write.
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
    while time.monotonic() < end:
        if is_running():
            return
        if process.poll() is not None:
            # It also ends when another command started one at the same moment.
            end = min(end, time.monotonic() + OTHER_SECONDS)
            while time.monotonic() < end:
                if is_running():
                    return
                time.sleep(POLL_SECONDS)
            raise LaunchFailed(f"The daemon did not start: {_last_line(log, before)}")
        time.sleep(POLL_SECONDS)
    raise LaunchFailed(f"The daemon did not start in time. See {log}")


def stop() -> bool:
    """End the daemon and wait until it has cleaned up. Return False if none was running."""
    if not is_running():
        return False
    pid = client.Client().get("/health")["pid"]
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    end = time.monotonic() + STOP_SECONDS
    while time.monotonic() < end:
        if _has_ended(pid):
            return True
        time.sleep(POLL_SECONDS)
    raise LaunchFailed(f"The daemon, process {pid}, did not stop in time.")


def code_version() -> str:
    """Identify the code of this copy of Retep, to notice a daemon that runs older code."""
    digest = hashlib.sha256()
    folder = Path(__file__).parent
    for file in sorted(folder.rglob("*.py")):
        digest.update(str(file.relative_to(folder)).encode() + b"\0")
        digest.update(file.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


def _has_ended(pid: int) -> bool:
    """Say whether that daemon has let go of its lock. A login service may hold it again."""
    try:
        with open(paths.home() / "daemon.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        try:
            return client.Client().get("/health")["pid"] != pid
        except (client.DaemonUnavailable, client.RequestFailed):
            return False
    return True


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
