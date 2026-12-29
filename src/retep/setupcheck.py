"""Tries a project's setup command in a copy of its own, without an agent.

It runs as before a job's agent, outside any sandbox, so whoever calls this has made sure that
the person allowed it for this commit. The copy is deleted afterwards, and no branch is left.

While a copy exists, its project's folder of setup checks holds a note of it, and
descendants.json names what runs. A daemon that was killed during a check leaves both, and the
next one ends what still runs and removes the copy, by start.
"""

import json
import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from retep import attemptfiles, isolation, jobinput, paths, processes, render
from retep.gitio import GitError, run_git
from retep.models import Project
from retep.redact import redact

log = logging.getLogger(__name__)

SECONDS = 900  # for the command
# How long a daemon that ends waits for its checks. launchd kills it after 20 seconds.
STOP_SECONDS = 10
# How long after the command is looked for what it started. As the supervisor does.
REFRESH_SECONDS = 1
TOO_LONG = "It took longer than {seconds} s."
STOPPED = "Retep was stopped during the check."
FROM_OUTSIDE = "Something other than Retep ended it, so this says nothing about setup. Try it again."
# The only command ever named for what is left: Retep then removes it under its own checks.
TRY_AGAIN = "To try again: retep daemon restart"


@dataclass
class SetupCheck:
    """How a try of a setup command ended. cause and left are fit to show."""

    ok: bool
    exit_code: int | None  # None if it was ended before it was done
    cause: str | None
    log: Path  # all it printed, as it was
    seconds: float
    left: str | None = None  # what could not be removed afterwards, and why


@dataclass
class _Running:
    """A check that is under way, or the cleaning up after earlier ones."""

    refusal: str  # what another check of the project is told meanwhile
    stop: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)


# By project ID. _closing is set once no further check may begin.
_running: dict[str, _Running] = {}
_closing = False
_lock = threading.Lock()


def check(project: Project, command: str, commit: str | None = None) -> SetupCheck:
    """Run the command in a fresh copy of the project, at this commit or else at what is checked out.

    Raises ValueError while another check of the project runs or once Retep is stopping, and
    IsolationError if no copy can be made.
    """
    running = _Running(f"A check of {project.name} is already running.")
    with _lock:
        if _closing:
            raise ValueError("Retep is stopping, so no check is started.")
        if project.id in _running:
            raise ValueError(_running[project.id].refusal)
        _running[project.id] = running
    try:
        folder = _marked_folder(project.id)
        copy_id = isolation.new_check_id()
        note = folder / f"{copy_id}.json"
        # Before the copy: a daemon that is killed while it is made must find it.
        _write_note(note, project, None)
        try:
            workspace = isolation.create(project, copy_id, commit)
        except isolation.IsolationError:
            note.unlink()  # create has put away what it made.
            raise
        _write_note(note, project, workspace)
        try:
            result, is_gone = _run(command, workspace.path, folder, running.stop)
        except BaseException:
            if processes.stop_leftovers(folder):
                _finish(note, project, copy_id, workspace)
            raise
        if is_gone:
            result.left = _finish(note, project, copy_id, workspace)
        else:
            # Something still runs there, and could write or mount while it is deleted.
            problem = "Not everything that setup started has ended. End it first."
            result.left = _left(project, copy_id, workspace, problem)[0]
        return result
    finally:
        _release(project.id, running)


def start(projects: list[Project]) -> None:
    """Let checks begin, and clean up in the background after those of a daemon that was killed."""
    global _closing
    found = {}
    for project in projects:
        found[project.id] = project
    waiting = []
    with _lock:
        _closing = False
        for folder, notes in _notes().items():
            if folder.name in _running:
                continue
            project = found.get(folder.name)
            name = folder.name if project is None else project.name
            running = _Running(f"An earlier check of {name} is still being cleaned up.")
            # Claimed before the daemon takes requests, so none overwrites descendants.json.
            _running[folder.name] = running
            waiting.append((folder, notes, project, running))
    if waiting:
        threading.Thread(target=_clean_up, args=(waiting,), daemon=True).start()


def stop_all() -> None:
    """End every check that runs, let no other begin, and wait until their copies are removed."""
    global _closing
    with _lock:
        _closing = True
        for running in _running.values():
            running.stop.set()
    wait_until_idle(STOP_SECONDS)


def wait_until_idle(seconds: float) -> None:
    """Wait until no check and no cleaning up is under way, at most this long."""
    with _lock:
        found = list(_running.values())
    end = time.monotonic() + seconds
    for running in found:
        running.done.wait(max(0, end - time.monotonic()))


def _release(project_id: str, running: _Running) -> None:
    with _lock:
        del _running[project_id]
    running.done.set()


def _marked_folder(project_id: str) -> Path:
    """Return the project's folder of setup checks, with the sandbox mark in it.

    processes.Family asks a sandboxed program whether it may read the mark and not the folder.
    Only an agent's may. Without the mark, the answer says nothing, so it has to be there first.
    """
    folder = paths.setup_check_folder(project_id).resolve()
    (folder / processes.SANDBOX_MARK).mkdir(mode=0o700, exist_ok=True)
    return folder


def _notes() -> dict[Path, list[Path]]:
    """Return the notes of copies that are not removed, by the folder of their project."""
    found = {}
    try:
        for note in sorted(paths.setup_checks().glob("*/check-*.json")):
            found.setdefault(note.parent, []).append(note)
    except OSError:
        log.exception("the notes of setup checks could not be read")
    return found


def _write_note(note: Path, project: Project, workspace: isolation.Workspace | None) -> None:
    saved = None if workspace is None else isolation.as_text(workspace)
    processes.write_json(note, {"project_id": project.id, "workspace": saved})


def _read_note(note: Path, project: Project) -> isolation.Workspace | None:
    """Return the workspace a note holds, or raise ValueError if it does not belong there.

    Its name, the project it was written for and the copy it names must agree with each other
    and with the folder it lies in. One that was copied or renamed could name a copy in use.
    """
    content = json.loads(note.read_text(encoding="utf-8"))
    saved = content["workspace"]
    belongs = isolation.CHECK_ID.fullmatch(note.stem) is not None
    belongs = belongs and content["project_id"] == note.parent.name == project.id
    if saved is not None:
        belongs = belongs and Path(saved["path"]).name == note.stem
        belongs = belongs and saved["branch"] == f"retep/{note.stem}"
    if not belongs:
        raise ValueError("the note is not the one of a copy for this project")
    if saved is None:
        return None
    return isolation.from_text(saved)


def _clean_up(waiting: list[tuple[Path, list[Path], Project | None, _Running]]) -> None:
    for folder, notes, project, running in waiting:
        try:
            # What a killed daemon started goes on until this ends it.
            is_gone = processes.stop_leftovers(_marked_folder(folder.name))
            for note in notes:
                if running.stop.is_set():
                    break
                if not is_gone:
                    log.warning("%s was not cleaned up: what its setup started still runs", note)
                elif project is None:
                    log.warning("%s was not cleaned up: there is no such project any more", note)
                else:
                    _settle(note, project)
        except Exception:
            log.exception("%s was not cleaned up", folder)
        finally:
            _release(folder.name, running)


def _settle(note: Path, project: Project) -> None:
    """Remove the copy that a note names, as far as an ordinary end would."""
    try:
        left = _finish(note, project, note.stem, _read_note(note, project))
        if left is not None:
            log.warning("%s was not cleaned up: %s", note, left)
    except Exception:
        log.exception("%s was not cleaned up", note)


def _finish(
    note: Path, project: Project, copy_id: str, workspace: isolation.Workspace | None
) -> str | None:
    """Delete the copy and its branch, and return what is left of them.

    The note is removed once nothing is left that another try could remove.

    workspace is None if the copy was never finished. Nothing ran in it then, and
    discard_unused puts away what there is.
    """
    problem = None
    try:
        # One that is gone already needs no deleting.
        if workspace is not None and (os.path.lexists(workspace.path) or workspace.git_dir.is_dir()):
            isolation.delete_copy(workspace, project.path)
    except isolation.IsolationError as error:
        problem = str(error)
    try:
        # A copy that git still knows stays where it is, with its branch: discard_unused
        # would move it.
        if workspace is None or not os.path.lexists(workspace.path) or not workspace.git_dir.is_dir():
            isolation.discard_unused(project, copy_id)
    except (isolation.IsolationError, RuntimeError, OSError) as error:
        is_refused = type(error) is isolation.IsolationError and workspace is not None
        if not is_refused or not isolation.delete_check_branch(workspace, project.path):
            problem = problem or str(error)
    left, try_again = _left(project, copy_id, workspace, problem)
    if workspace is None and left is None:
        log.info("the copy %s of %s was never finished, so it is gone or set aside", copy_id, project.name)
    if not try_again:
        try:
            note.unlink(missing_ok=True)
        except OSError:
            log.exception("%s could not be removed", note)
    return left


def _left(
    project: Project, copy_id: str, workspace: isolation.Workspace | None, problem: str | None
) -> tuple[str | None, bool]:
    """Say what of a copy and its branch is still there and why, and whether to try again.

    No command that deletes is ever named: run by hand, it would go without the checks that
    kept Retep from deleting, and could empty a volume that is mounted in the copy.
    """
    said = []
    try_again = False
    try:
        copy = paths.worktree_folder(copy_id) if workspace is None else workspace.path
        if os.path.lexists(copy):
            said.append(f"The copy is still at {copy}.")
            if workspace is None or workspace.git_dir.is_dir():
                try_again = True
            else:
                said.append("git no longer knows it, so it is yours to delete.")
            # Behind a link is somebody else's folder, whose volumes are not the copy's.
            if not copy.is_symlink():
                mounted = isolation.mounts_in(copy)
                if mounted:
                    named = ", ".join(str(at) for at in mounted)
                    said.append(f"Mounted there: {named}. Unmount them first.")
    except isolation.IsolationError as error:
        said.append(f"{str(error).rstrip('.')}.")
    except (OSError, RuntimeError) as error:
        try_again = True
        said.append(f"Its copy could not be looked at: {error}.")
    try:
        refs = [f"refs/heads/retep/{copy_id}"]
        # An unfinished copy is meant to be set aside, with its branch. A finished one is not.
        if workspace is not None:
            refs.append(f"refs/heads/retep/{paths.SET_ASIDE}/{copy_id}")
        format_of = "--format=%(refname:lstrip=2) %(objectname)"
        for line in run_git(project.path, ["for-each-ref", format_of, *refs]).splitlines():
            branch, tip = line.split(" ")
            said.append(f"The branch {branch} is still there.")
            if branch != f"retep/{copy_id}":
                continue
            if workspace is not None and tip != workspace.base_commit:
                said.append("It holds commits that setup made.")
            else:
                try_again = True
    except (GitError, OSError) as error:
        try_again = True
        said.append(f"Its branch could not be looked for: {error}.")
    if not said:
        return None, False
    if problem is not None:
        first = f"{problem.rstrip('.')}."
        if first in said:
            said.remove(first)
        said.insert(0, first)
    if try_again:
        said.append(TRY_AGAIN)
    text = render.clean(redact(" ".join(said)))
    log.warning("the check of %s left something behind: %s", project.name, text)
    return text, try_again


def _run(command: str, copy: Path, folder: Path, stop: threading.Event) -> tuple[SetupCheck, bool]:
    """Run the command in the copy to its end, the limit or a stop, and end all it started.

    Also return whether all of it is gone.
    """
    output = folder / "setup.log"
    if stop.is_set():
        output.write_bytes(b"")
        return SetupCheck(False, None, STOPPED, output, 0), True
    launch = jobinput.setup_launch(command, copy)
    environment = launch["environment"]
    # As for an attempt, so that processes.Family knows what belongs to this check.
    environment[processes.MARKER] = str(folder)
    # What an earlier check could not end is followed and noted on.
    earlier = processes.descendants(folder)
    began = time.monotonic()
    with output.open("wb") as written:
        process = subprocess.Popen(
            launch["command"],
            env=environment,
            cwd=copy,
            stdin=subprocess.DEVNULL,
            stdout=written,
            stderr=written,
            start_new_session=True,
        )
    records = [processes.identify(process.pid), *earlier]
    family = processes.Family(records, marker=str(folder))
    try:
        try:
            ended = _wait(process.pid, family, folder, began + SECONDS, stop)
        finally:
            is_gone = family.stop(processes.KILL_SECONDS)
            processes.save_descendants(family, folder)
    finally:
        family.close()
    seconds = time.monotonic() - began
    try:
        exit_code = process.wait(1)
    except subprocess.TimeoutExpired:
        exit_code = None
        is_gone = False

    cause = None
    if stop.is_set():
        exit_code = None
        cause = STOPPED
    elif not ended:
        exit_code = None
        cause = TOO_LONG.format(seconds=SECONDS)
    elif exit_code is not None:
        from_outside, cause = attemptfiles.setup_end(exit_code, output)
        if from_outside:
            exit_code = None
            cause = FROM_OUTSIDE
    if cause is None and not is_gone:
        cause = "Not everything the setup command started could be stopped."
    if cause is not None:
        cause = render.clean(cause)
    return SetupCheck(cause is None, exit_code, cause, output, seconds), is_gone


def _wait(
    pid: int, family: processes.Family, folder: Path, limit: float, stop: threading.Event
) -> bool:
    """Wait until the command ends, at most to the limit or a stop. Say whether it ended.

    What runs is saved as it changes, for a daemon that finds this one killed.
    """
    next_check = time.monotonic()
    saved = {}
    while True:
        if family.known != saved and processes.save_descendants(family, folder):
            saved = dict(family.known)
        # WNOWAIT keeps the ended program's ID reserved while its group is being stopped.
        if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
            return True
        now = time.monotonic()
        if stop.is_set() or now >= limit:
            return False
        if now >= next_check:
            family.refresh()
            next_check = now + REFRESH_SECONDS
        family.follow(processes.POLL_SECONDS)
