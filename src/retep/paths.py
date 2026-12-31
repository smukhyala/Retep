"""Locations of everything Retep stores, and one spelling for every path."""

import contextlib
import ctypes
import json
import os
import secrets
import shutil
import stat
import struct
import sys
from pathlib import Path

# From macOS's sys/attr.h.
ATTR_BIT_MAP_COUNT = 5
ATTR_CMN_FULLPATH = 0x08000000
FULL_PATH_BYTES = 4096
SET_ASIDE = "set-aside"
# macOS has room for 104, with a zero at the end.
MOST_SOCKET_BYTES = 103
# Every program shares it, but its path is short for everybody. /tmp is only a link to it.
SHORT_TEMPORARY = Path("/private/tmp")


def true_path(path: Path) -> Path:
    """Resolve a path and spell it as the disk does, so that equal places compare equal.

    A Mac's disk opens "App" as "app" too. What does not exist keeps the spelling given.
    """
    resolved = path.resolve()
    if sys.platform != "darwin":
        return resolved
    missing = []
    for folder in [resolved, *resolved.parents]:
        spelled = _spelling_on_disk(folder)
        if spelled is not None:
            return spelled.joinpath(*reversed(missing))
        missing.append(folder.name)
    return resolved


def is_inside(path: Path, folder: Path) -> bool:
    """Like Path.is_relative_to, for places that may be gone, so letter case is ignored."""
    return Path(str(path).casefold()).is_relative_to(str(folder).casefold())


def _spelling_on_disk(path: Path) -> Path | None:
    """Ask the system for a path's own spelling. Nothing is opened, so nothing is refused."""
    request = struct.pack("HHIIIII", ATTR_BIT_MAP_COUNT, 0, ATTR_CMN_FULLPATH, 0, 0, 0, 0)
    answer = ctypes.create_string_buffer(FULL_PATH_BYTES)
    failed = ctypes.CDLL(None).getattrlist(
        os.fsencode(path), request, answer, ctypes.c_size_t(FULL_PATH_BYTES), ctypes.c_uint32(0)
    )
    if failed:
        return None
    # The total length comes first, then where the text starts, counted from here, and its length.
    offset, length = struct.unpack_from("iI", answer, 4)
    text = answer.raw[4 + offset : 4 + offset + length].rstrip(b"\0")
    if not text:
        return None
    return Path(os.fsdecode(text))


def is_dir(path: Path) -> bool:
    """Like Path.is_dir, but a path that may not be looked at is not a folder."""
    try:
        return path.is_dir()
    except (OSError, ValueError):
        return False


def location() -> Path:
    """Return where Retep's private folder is or would be, without creating it."""
    override = os.environ.get("RETEP_HOME")
    if override:
        return Path(override)
    return Path.home() / ".retep"


def home() -> Path:
    """Return Retep's private folder, creating it with mode 0700."""
    folder = location()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def save_json(file: Path, data) -> None:
    """Replace a file in one step, so that a reader sees the old content or the new. Only this user can read it."""
    temporary = file.with_name(file.name + ".new")
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
    os.replace(temporary, file)


def db_path() -> Path:
    """Return the database file's location."""
    return home() / "retep.db"


def socket_path() -> Path:
    """Return the daemon socket's location."""
    return home() / "retep.sock"


def socket_problem() -> str | None:
    """Return one line if no socket can have the path of the daemon's, or None."""
    folders = [location()]
    if os.environ.get("RETEP_HOME"):
        # The daemon is given the folder without links, which can be longer.
        folders.append(location().resolve())
    for folder in folders:
        if len(os.fsencode(folder / "retep.sock")) > MOST_SOCKET_BYTES:
            return (
                f"The path of {folder} is too long for Retep's background service."
                " In your shell's settings, set RETEP_HOME to a shorter folder."
            )
    return None


def job_folder(job_id: str) -> Path:
    """Return a job's folder, creating it. job_id is the whole ID.

    It holds prompt.md, report.json, diff.patch and the attempts, and making-worktree while
    the runner makes the job's worktree.
    """
    return _private_folder("jobs", job_id)


def attempt_folder(job_id: str, number: int) -> Path:
    """Return the folder of one attempt, creating it.

    It holds launch.json, prompt.txt, schema.json, process.json, setup.log, setup.json,
    output.jsonl, errors.log, descendants.json, events.jsonl and result.json, the empty folder
    sandbox-mark, stop-requested once the person has asked for it to end, and
    limit-reached once Retep has, because the job used all the tokens it may. In a team, folders
    changed-by-setup.<random> hold files of the copy that setup had changed and Retep replaced,
    and made-by-setup.json names those that it added.
    """
    return _private_folder("jobs", job_id, "attempts", str(number))


def setup_checks() -> Path:
    """Return where the folders of setup checks are, without creating it."""
    return location() / "setup-checks"


def setup_check_folder(project_id: str) -> Path:
    """Return the folder of a project's setup checks, creating it.

    It holds setup.log of the newest one, the empty folder sandbox-mark, descendants.json,
    and a note check-<hex>.json for each copy that is not removed yet.
    """
    return _private_folder("setup-checks", project_id)


def temporary_folder(job_id: str) -> Path:
    """Return a job's private temporary folder, creating it."""
    return _private_folder("tmp", job_id)


def temporary_length(job_id: str) -> int:
    """Return how long the true path of temporary_folder is, without creating it."""
    return len(str((location() / "tmp" / _checked_name(job_id)).resolve()))


def short_temporary_folder(job_id: str) -> Path:
    """Return a private temporary folder with a short path for a job, creating it.

    It is below a folder for this person alone. Either may be gone at any time, because macOS
    clears old files there. Anything unexpected in their place raises RuntimeError and stays.
    """
    _checked_name(job_id)
    person = _short_root()
    shared = os.open(SHORT_TEMPORARY, os.O_RDONLY | os.O_DIRECTORY)
    try:
        above = _open_own(person, shared, create=True)
    finally:
        os.close(shared)
    try:
        os.close(_open_own(person / job_id, above, create=True))
    finally:
        os.close(above)
    return person / job_id


def remove_short_temporary_folder(job_id: str) -> None:
    """Remove a job's short temporary folder with all in it, if it is there. No link is followed.

    Raises RuntimeError if the folder above is not this person's alone, and OSError if
    something cannot be removed.
    """
    _checked_name(job_id)
    shared = os.open(SHORT_TEMPORARY, os.O_RDONLY | os.O_DIRECTORY)
    try:
        above = _open_own(_short_root(), shared, create=False)
    except FileNotFoundError:
        return
    finally:
        os.close(shared)
    try:
        _open_up(job_id, above)
        with contextlib.suppress(FileNotFoundError):
            shutil.rmtree(job_id, dir_fd=above)
    finally:
        os.close(above)


def worktree_folder(job_id: str) -> Path:
    """Return where a job's worktree goes. Git creates it, below a folder only this person can read.

    It is not created here, because a git that fails removes the folder it was given.
    """
    # Only the folder above may be a link. This one is never followed, also if it becomes one.
    folder = _private_folder("worktrees").resolve() / _checked_name(job_id)
    if folder.is_symlink():
        raise RuntimeError(f"{folder} is a link, so it is not used.")
    return folder


def new_worktree_place(job_id: str) -> Path:
    """Return a path for git to make a worktree at. Nothing is there, and nobody can guess it.

    A git that fails deletes the folder it was making, with all in it. So it never makes one
    where a person or a program could know to put something.
    """
    return Path(worktree_places(job_id) + secrets.token_hex(16))


def worktree_places(job_id: str) -> str:
    """Return what every new_worktree_place of a job begins with."""
    return str(_private_folder("worktrees", "being-made").resolve() / _checked_name(job_id)) + "."


def old_links() -> Path:
    """Return the folder for .git files that were exchanged after a project moved."""
    return _private_folder("worktrees", "old-links")


def set_aside_root() -> Path:
    """Return where the folders are that jobs no longer need, without creating it.

    It is beside the jobs' own, so on the same disk, where moving a folder is a single step.
    """
    return location() / "worktrees" / SET_ASIDE


def new_set_aside_folder(job_id: str) -> Path:
    """Return an empty folder below set_aside_root for a job, creating it unless one is left over.

    One that is empty is used again, and never removed: it may have been given tags or an
    access list, which removing it would lose.
    """
    root = _private_folder("worktrees", SET_ASIDE).resolve()
    number = 1
    while True:
        folder = root / (job_id if number == 1 else f"{job_id}.{number}")
        try:
            folder.mkdir(mode=0o700)
            return folder
        except FileExistsError:
            if folder.is_dir() and not folder.is_symlink() and not os.listdir(folder):
                return folder
            number += 1


def _checked_name(name: str) -> str:
    if name in ("", ".", "..") or "/" in name:
        raise ValueError(f'"{name}" is not a folder name.')
    return name


def _private_folder(*names: str) -> Path:
    """Create a folder below home(), and each one above it, with mode 0700.

    A link in the place of a job's folder, or of one in it, is refused: an agent may have put
    it there. The person may have moved the folder of all jobs to another disk.
    """
    for name in names:
        _checked_name(name)
    folder = home()
    for name in names:
        folder = folder / name
        if folder.parent != home() and folder.is_symlink():
            raise RuntimeError(f"{folder} is a link, so it is not used.")
        folder.mkdir(mode=0o700, exist_ok=True)
        folder.chmod(0o700)
    return folder


def _short_root() -> Path:
    """Return the folder of this person's short temporary folders."""
    return SHORT_TEMPORARY / f"r{os.getuid()}"


def _open_own(folder: Path, parent: int, create: bool) -> int:
    """Open a folder that only this person can use, or raise RuntimeError.

    parent is the open folder above it, so that nobody can exchange that meanwhile.
    """
    if create:
        with contextlib.suppress(FileExistsError):
            os.mkdir(folder.name, 0o700, dir_fd=parent)
    found = os.lstat(folder.name, dir_fd=parent)
    if stat.S_ISLNK(found.st_mode):
        raise RuntimeError(f"{folder} is a link, so it is not used.")
    if not stat.S_ISDIR(found.st_mode):
        raise RuntimeError(f"{folder} is not a folder, so it is not used.")
    if found.st_uid != os.getuid():
        raise RuntimeError(f"{folder} belongs to another user, so it is not used.")
    if stat.S_IMODE(found.st_mode) & 0o077:
        raise RuntimeError(f"{folder} is open to other users, so it is not used.")
    opened = os.open(folder.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    if not os.path.samestat(found, os.fstat(opened)):
        os.close(opened)
        raise RuntimeError(f"{folder} was exchanged just now, so it is not used.")
    return opened


def _open_up(name: str, parent: int) -> None:
    """Let this person change every folder in a tree, since tools close some of their caches."""
    # What fails here is told by the removal that follows.
    with contextlib.suppress(OSError):
        os.chmod(name, 0o700, dir_fd=parent, follow_symlinks=False)
        for _, folders, _, opened in os.fwalk(name, dir_fd=parent):
            for folder in folders:
                with contextlib.suppress(OSError):
                    os.chmod(folder, 0o700, dir_fd=opened, follow_symlinks=False)
