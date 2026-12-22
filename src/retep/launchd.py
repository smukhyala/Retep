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

from retep import paths

LABEL = "com.sanjay.retep"
ATTEMPTS = 5
RETRY_SECONDS = 0.5

Runner = Callable[[list[str]], subprocess.CompletedProcess]


class LaunchdError(Exception):
    """launchctl refused a request. The message is one line to show."""


def run_launchctl(args: list[str]) -> subprocess.CompletedProcess:
    """Run launchctl with these arguments."""
    command = ["/bin/launchctl"]
    command.extend(args)
    return subprocess.run(command, capture_output=True, text=True, timeout=30)


def plist() -> bytes:
    """Return the service definition."""
    search = [
        str(Path.home() / ".local" / "bin"),
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    environment = {"PATH": ":".join(search)}
    home = paths.home()
    if os.environ.get("RETEP_HOME"):
        # launchd starts in another folder, so a relative override must not stay relative.
        home = home.resolve()
        environment["RETEP_HOME"] = str(home)
    # The retep script sits beside the interpreter that is running now.
    program = Path(sys.executable).parent / "retep"
    log = str(home / "daemon.log")
    data = {
        "Label": LABEL,
        "ProgramArguments": [str(program), "daemon", "run"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "EnvironmentVariables": environment,
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "Umask": 0o077,
    }
    return plistlib.dumps(data)


def install(
    confirm: Callable[[str], bool] | None = None,
    *,
    folder: Path | None = None,
    run: Runner | None = None,
) -> bool:
    """Write the service definition and start the service.

    When confirm is given, it receives the definition as text, and nothing
    changes unless it returns True. Returns whether the service was installed.
    """
    content = plist()
    if confirm is not None and not confirm(content.decode()):
        return False
    if run is None:
        run = run_launchctl
    path = _plist_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)

    # Unload an earlier copy. This fails harmlessly when none is loaded.
    run(["bootout", _target()])
    # bootout can return before the old service has gone, so try a few times.
    for attempt in range(ATTEMPTS):
        result = run(["bootstrap", _domain(), str(path)])
        if result.returncode == 0:
            return True
        if attempt < ATTEMPTS - 1:
            time.sleep(RETRY_SECONDS)
    path.unlink()
    raise LaunchdError("launchctl could not start the service: " + result.stderr.strip())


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


def _plist_path(folder: Path | None) -> Path:
    if folder is None:
        folder = Path.home() / "Library" / "LaunchAgents"
    return folder / (LABEL + ".plist")


def _domain() -> str:
    return "gui/" + str(os.getuid())


def _target() -> str:
    return _domain() + "/" + LABEL
