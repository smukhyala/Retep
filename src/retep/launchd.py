"""Installs and removes the launchd user service.

The LaunchAgents folder and the launchctl runner can both be passed in.
"""

import os
import plistlib
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from xml.parsers.expat import ExpatError

from retep import paths

LABEL = "com.sanjay.retep"
# launchd gives a service 20 seconds to stop before killing it.
STOP_ATTEMPTS = 50
START_ATTEMPTS = 5
RETRY_SECONDS = 0.5

Runner = Callable[[list[str]], subprocess.CompletedProcess]


class LaunchdError(RuntimeError):
    """The service could not be changed. The message is one line to show."""


def run_launchctl(args: list[str]) -> subprocess.CompletedProcess:
    """Run launchctl with these arguments."""
    command = ["/bin/launchctl"]
    command.extend(args)
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as error:
        raise LaunchdError(f"launchctl {args[0]} did not finish.") from error


def plist() -> bytes:
    """Return the service definition."""
    search = [
        str(Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    environment = {"PATH": ":".join(search)}
    home = paths.location()
    if os.environ.get("RETEP_HOME"):
        # launchd starts in another folder, so a relative override must not stay relative.
        home = home.resolve()
        environment["RETEP_HOME"] = str(home)
    log = str(home / "daemon.log")
    data = {
        "Label": LABEL,
        "ProgramArguments": [str(program()), "daemon", "run"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "EnvironmentVariables": environment,
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "Umask": 0o077,
    }
    return plistlib.dumps(data)


def install(
    confirm: Callable[[str], bool],
    *,
    folder: Path | None = None,
    run: Runner | None = None,
) -> bool:
    """Write the service definition and start the service.

    confirm receives the definition as text, and nothing changes unless it
    returns True. Returns whether the service was installed.
    """
    if not program().is_file():
        raise LaunchdError(f"{program()} does not exist, so the service could not start.")
    content = plist()
    if not confirm(content.decode()):
        return False
    if run is None:
        run = run_launchctl
    # launchd opens the log inside this folder before the daemon could create it.
    paths.home()
    _stop_earlier(run)

    path = _plist_path(folder)
    previous = None
    if path.is_file():
        previous = path.read_bytes()
    _write(path, content)
    try:
        _start(run, path)
    except LaunchdError as error:
        if previous is None:
            path.unlink()
            raise
        _write(path, previous)
        raise LaunchdError(f"{error} The earlier definition was kept, but is stopped.") from error
    return True


def uninstall(*, folder: Path | None = None, run: Runner | None = None) -> None:
    """Stop the service and remove its definition."""
    if run is None:
        run = run_launchctl
    result = run(["bootout", _target()])
    if result.returncode != 0:
        # A failed bootout is fine only if the service is not loaded.
        if run(["print", _target()]).returncode == 0:
            raise LaunchdError("launchctl could not stop the service: " + result.stderr.strip())
    _plist_path(folder).unlink(missing_ok=True)


def is_loaded(*, folder: Path | None = None, run: Runner | None = None) -> bool:
    """Say whether the service is installed and launchd starts it again whenever it ends."""
    if not _serves_this_home(folder):
        return False
    if run is None:
        run = run_launchctl
    return run(["print", _target()]).returncode == 0


def kick(*, folder: Path | None = None, run: Runner | None = None) -> bool:
    """Start the installed service now. Return False if it is not installed or not loaded."""
    if not _serves_this_home(folder):
        return False
    if run is None:
        run = run_launchctl
    return run(["kickstart", _target()]).returncode == 0


def _serves_this_home(folder: Path | None) -> bool:
    """Say whether a service is installed, and for the same RETEP_HOME as this process."""
    try:
        definition = plistlib.loads(_plist_path(folder).read_bytes())
        served = definition.get("EnvironmentVariables", {}).get("RETEP_HOME")
    except (OSError, plistlib.InvalidFileException, ExpatError, ValueError, AttributeError):
        return False
    if served is None:
        served = Path.home() / ".retep"
    return Path(str(served)).resolve() == paths.location().resolve()


def _stop_earlier(run: Runner) -> None:
    """Unload an earlier copy and wait until it has gone. None being loaded is fine."""
    result = run(["bootout", _target()])
    for attempt in range(STOP_ATTEMPTS):
        if run(["print", _target()]).returncode != 0:
            return
        time.sleep(RETRY_SECONDS)
    raise LaunchdError(
        "The service that is already running did not stop, so nothing was installed. "
        + result.stderr.strip()
    )


def _start(run: Runner, path: Path) -> None:
    for attempt in range(START_ATTEMPTS):
        result = run(["bootstrap", _domain(), str(path)])
        if result.returncode == 0:
            return
        time.sleep(RETRY_SECONDS)
    raise LaunchdError("launchctl could not start the service: " + result.stderr.strip())


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)


def program() -> Path:
    """Return the retep script, which sits beside the interpreter that is running now."""
    return Path(sys.executable).parent / "retep"


def _plist_path(folder: Path | None) -> Path:
    if folder is None:
        folder = Path.home() / "Library" / "LaunchAgents"
    return folder / (LABEL + ".plist")


def _domain() -> str:
    return "gui/" + str(os.getuid())


def _target() -> str:
    return _domain() + "/" + LABEL
