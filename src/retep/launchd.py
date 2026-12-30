"""Installs and removes the launchd user service.

The LaunchAgents folder and the launchctl runner can both be passed in.
"""

import os
import plistlib
import shlex
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from xml.parsers.expat import ExpatError

from retep import paths

LABEL = "io.github.smukhyala.retep"
# What the service was called before. One that a person has under this name goes on working until
# they install or uninstall, so it is looked for too.
OLD_LABEL = "com.sanjay.retep"
# The first one that is there and serves this home counts.
LABELS = (LABEL, OLD_LABEL)
# What jobs and the daemon run. The person may keep them where only their shell looks.
PROGRAMS = ("codex", "claude", "node", "npm", "uv")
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


def search_path() -> list[str]:
    """Return the folders in which the service looks for programs.

    First those where this process finds PROGRAMS, as they are named on its PATH: a link to
    the version in use stays a link. They keep their order there, or an older program could
    come first. Then the usual ones.
    """
    usual = [
        str(Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    holding = []
    for name in PROGRAMS:
        found = shutil.which(name)
        if found is not None:
            holding.append(str(Path(found).parent))
    folders = []
    for entry in os.environ.get("PATH", os.defpath).split(os.pathsep):
        folder = str(Path(entry))
        if folder in holding and folder not in folders and (folder in usual or _problem(folder) is None):
            folders.append(folder)
    for folder in usual:
        if folder not in folders:
            folders.append(folder)
    return folders


def left_out(name: str, exactly: bool = False) -> str | None:
    """Say why the service will not find a program that this process finds, and what helps.

    Return None if it will, or if this process does not find it either. With exactly, another
    program of that name does not count.
    """
    found = shutil.which(name)
    if found is None:
        return None
    other = shutil.which(name, path=":".join(search_path()))
    if other is not None and (not exactly or os.path.realpath(other) == os.path.realpath(found)):
        return None
    folder = str(Path(found).parent)
    problem = _problem(folder)
    if problem is None:
        return None
    reason, remedy = problem
    if remedy is None:
        remedy = f"Install {name} in a folder of your own, then run:"
    return f"It leaves out {folder}, because {reason}. {remedy} retep daemon install"


def _problem(folder: str) -> tuple[str, str | None] | None:
    """Return why the service may not run programs from a folder, and what helps, or None if it may.

    The folder must be there wherever the service starts, and no other user of the Mac may be
    able to put a program into it. What helps is None where only another folder does.
    """
    if not os.path.isabs(folder):
        return "your PATH does not name it in full", "Name it from / on in your PATH, then run:"
    try:
        found = os.stat(folder)
    except OSError:
        return "it cannot be looked at", None
    if found.st_uid not in (0, os.getuid()):
        return "it belongs to another user", None
    if found.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        command = f"chmod go-w {shlex.quote(folder)}"
        if found.st_uid != os.getuid():
            command = "sudo " + command
        return "others can write to it", f"Run: {command}, then:"
    return None


def plist() -> bytes:
    """Return the service definition."""
    environment = {"PATH": ":".join(search_path())}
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

    It takes the place of an earlier one, also of one with the old name. confirm receives
    the definition as text, and nothing changes unless it returns True. Returns whether the
    service was installed.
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
    # Read before anything is stopped, because one that cannot be read could not be put back.
    earlier = {}
    for label in LABELS:
        path = _plist_path(folder, label)
        if path.is_file():
            earlier[path] = path.read_bytes()
    # With both there, only the one that counts is put back: the next login would load two.
    kept = installed_label(folder)
    if kept is None:
        for label in LABELS:
            if kept is None and _plist_path(folder, label) in earlier:
                kept = label
    stopped = None
    for label in LABELS:
        try:
            if _stop(run, label):
                stopped = label
        except LaunchdError as error:
            if stopped is None:
                raise
            raise LaunchdError(f"{error} {_start_again(run, folder, stopped)}") from error

    path = _plist_path(folder, LABEL)
    has_tried = False
    try:
        _write(path, content)
        # Before the start: with both files there, the next login would start two services.
        _plist_path(folder, OLD_LABEL).unlink(missing_ok=True)
        has_tried = True
        _start(run, path)
    except (OSError, LaunchdError) as error:
        message = str(error)
        may_run = has_tried and not _is_stopped(run)
        _put_back(folder, earlier, kept)
        if kept is not None:
            message += f" The earlier definition was kept, but is stopped: {kept}."
        for label in LABELS:
            file = _plist_path(folder, label)
            if label != kept and file in earlier and not file.exists():
                message += f" Removed: {label}."
        if may_run:
            message += " The new service may still be running. To end it, run: retep daemon uninstall, then: retep daemon install"
        raise LaunchdError(message) from error
    return True


def uninstall(*, folder: Path | None = None, run: Runner | None = None) -> None:
    """Stop the service and remove its definition, under either name."""
    if run is None:
        run = run_launchctl
    for label in LABELS:
        result = run(["bootout", _target(label)])
        if result.returncode != 0:
            # A failed bootout is fine only if the service is not loaded.
            if run(["print", _target(label)]).returncode == 0:
                raise LaunchdError("launchctl could not stop the service: " + result.stderr.strip())
        _plist_path(folder, label).unlink(missing_ok=True)


def installed_label(folder: Path | None = None) -> str | None:
    """Return the name of the service that is installed for this RETEP_HOME, or None."""
    for label in LABELS:
        if _serves_this_home(folder, label):
            return label
    return None


def is_loaded(*, folder: Path | None = None, run: Runner | None = None) -> bool:
    """Say whether the service is installed and launchd starts it again whenever it ends."""
    return _ask_installed("print", folder, run)


def kick(*, folder: Path | None = None, run: Runner | None = None) -> bool:
    """Start the installed service now. Return False if it is not installed or not loaded."""
    return _ask_installed("kickstart", folder, run)


def _ask_installed(verb: str, folder: Path | None, run: Runner | None) -> bool:
    """Try this on the services of this home until launchctl accepts one. Say whether it did.

    With both names there, launchd may hold only the old one, which then is the one that runs.
    """
    if run is None:
        run = run_launchctl
    for label in LABELS:
        if _serves_this_home(folder, label) and run([verb, _target(label)]).returncode == 0:
            return True
    return False


def _serves_this_home(folder: Path | None, label: str) -> bool:
    """Say whether a service is installed, and for the same RETEP_HOME as this process."""
    try:
        definition = plistlib.loads(_plist_path(folder, label).read_bytes())
        served = definition.get("EnvironmentVariables", {}).get("RETEP_HOME")
    except (OSError, plistlib.InvalidFileException, ExpatError, ValueError, AttributeError):
        return False
    if served is None:
        served = Path.home() / ".retep"
    return Path(str(served)).resolve() == paths.location().resolve()


def _stop(run: Runner, label: str) -> bool:
    """Unload a service and wait until it has gone. Return False if it was not loaded."""
    result = run(["bootout", _target(label)])
    for attempt in range(STOP_ATTEMPTS):
        if run(["print", _target(label)]).returncode != 0:
            return result.returncode == 0 or attempt > 0
        time.sleep(RETRY_SECONDS)
    message = "The service that is already running did not stop, so nothing was installed. "
    raise LaunchdError((message + result.stderr.strip()).strip())


def _start_again(run: Runner, folder: Path | None, label: str) -> str:
    """Start a service that was stopped for an install that did not happen. Say how that went."""
    path = _plist_path(folder, label)
    if not path.is_file():
        return f"{label} was stopped, and has no definition to start it from."
    try:
        _start(run, path)
    except LaunchdError:
        return f"{label} was stopped, and could not be started again."
    return f"{label} was stopped, and started again."


def _is_stopped(run: Runner) -> bool:
    """Unload the new service, and say whether it has gone for certain.

    A start that did not finish in time may have loaded it all the same.
    """
    try:
        _stop(run, LABEL)
    except LaunchdError:
        return False
    return True


def _put_back(folder: Path | None, earlier: dict[Path, bytes], kept: str | None) -> None:
    """Undo a failed install: of the definitions, only the earlier one to be kept is left."""
    for label in LABELS:
        path = _plist_path(folder, label)
        if label != kept:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # In a folder that cannot be changed, nothing has been changed either.
                pass
        elif not path.is_file() or path.read_bytes() != earlier[path]:
            _write(path, earlier[path])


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


def _plist_path(folder: Path | None, label: str) -> Path:
    if folder is None:
        folder = Path.home() / "Library" / "LaunchAgents"
    return folder / (label + ".plist")


def _domain() -> str:
    return "gui/" + str(os.getuid())


def _target(label: str) -> str:
    return _domain() + "/" + label
