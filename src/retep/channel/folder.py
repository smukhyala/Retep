"""A channel that is a folder, such as one in iCloud Drive.

It holds inbox/, inbox/unreadable/, results/ and projects.txt. Others can write here, so
every folder is opened without following a link, and files are reached through that opening.
"""

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from retep.channel.base import Channel, ChannelError, EntryError, Message

LARGEST_FILE = 64 * 1024  # bytes
INBOX = "inbox"
UNREADABLE = "unreadable"
RESULTS = "results"
PROJECTS = "projects.txt"


@dataclass
class _File(Message):
    """A Message that remembers which file it was read from."""

    seen: tuple[int, int, int, int]


class FolderChannel(Channel):
    """The channel in a folder, which prepare creates if only that one is missing."""

    def __init__(self, folder: Path):
        """Use this folder. Nothing is touched before the first call."""
        self._folder = folder

    def prepare(self) -> None:
        """Create the folders, and prove that they can be written to."""
        with self._reaching():
            # Without iCloud Drive, creating the parents would make a folder that never syncs.
            try:
                self._folder.mkdir(mode=0o700, exist_ok=True)
            except FileNotFoundError as error:
                raise ChannelError(
                    f"{self._folder.parent} is not there. If it is in iCloud Drive, is that on?"
                ) from error
            with self._opened() as root:
                _make_folder(INBOX, root)
                _make_folder(RESULTS, root)
                _prove_writable(root)
            with self._opened(INBOX) as inbox:
                _make_folder(UNREADABLE, inbox)
            for names in [(INBOX,), (INBOX, UNREADABLE), (RESULTS,)]:
                with self._opened(*names) as folder:
                    _prove_writable(folder)

    def messages(self) -> list[Message]:
        """Return the files in inbox/, sorted by name."""
        result = []
        with self._reaching(), self._opened(INBOX) as inbox:
            for name in sorted(os.listdir(inbox)):
                if name.startswith("."):
                    continue
                message = _read(name, inbox)
                if message is not None:
                    result.append(message)
        return result

    def remove(self, message: Message) -> None:
        """Delete a file, but only if it is unchanged since it was read."""
        with self._reaching(), self._opened(INBOX) as inbox:
            if _unchanged(message, inbox):
                os.unlink(message.name, dir_fd=inbox)

    def set_aside(self, message: Message) -> None:
        """Move a file into inbox/unreadable/, never over another."""
        with self._reaching(), self._opened(INBOX) as inbox:
            if not _unchanged(message, inbox):
                return
            _make_folder(UNREADABLE, inbox)
            with self._opened(INBOX, UNREADABLE) as aside:
                name = _free_name(message.name, aside)
                os.rename(message.name, name, src_dir_fd=inbox, dst_dir_fd=aside)

    def publish(self, name: str, text: str) -> None:
        """Write results/<name>, whole or not at all."""
        with self._reaching(), self._opened(RESULTS) as results:
            _write_whole(name, text, results)

    def publish_projects(self, names: list[str]) -> None:
        """Write projects.txt, one name on each line.

        No line is empty, because a Shortcut would offer it as a project. A name that has
        line breaks is left out.
        """
        lines = []
        for name in names:
            if name.splitlines() == [name]:
                lines.append(name)
        text = "\n".join(lines)
        with self._reaching(), self._opened() as root:
            _write_whole(PROJECTS, text, root)

    @contextmanager
    def _reaching(self) -> Iterator[None]:
        """Turn what the system refuses into a ChannelError."""
        try:
            yield
        except OSError as error:
            reason = error.strerror or str(error)
            raise ChannelError(f"{self._folder} cannot be used: {reason}") from error

    @contextmanager
    def _opened(self, *names: str) -> Iterator[int]:
        """Open the channel's folder, or one below it, and give its descriptor."""
        path = self._folder
        descriptor = _open_folder(path, path, None)
        try:
            for name in names:
                path = path / name
                below = _open_folder(name, path, descriptor)
                os.close(descriptor)
                descriptor = below
            yield descriptor
        finally:
            os.close(descriptor)


def _open_folder(name: str | Path, path: Path, parent: int | None) -> int:
    """Open a folder unless it is a link. path is only for showing."""
    if stat.S_ISLNK(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
        raise ChannelError(f"{path} is a link, so it is not used.")
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)


def _make_folder(name: str, parent: int) -> None:
    """Create a folder. Whatever already has the name is left for _open_folder to judge."""
    try:
        os.mkdir(name, mode=0o700, dir_fd=parent)
    except FileExistsError:
        pass


def _identity(status: os.stat_result) -> tuple[int, int, int, int]:
    return (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns)


def _read(name: str, inbox: int) -> Message | None:
    """Return one entry of the inbox, or None for a folder and for what is gone again."""
    try:
        status = os.stat(name, dir_fd=inbox, follow_symlinks=False)
    except FileNotFoundError:
        return None
    seen = _identity(status)
    if stat.S_ISDIR(status.st_mode):
        return None
    if stat.S_ISLNK(status.st_mode):
        return _File(name, None, "It is a link.", seen)
    if not stat.S_ISREG(status.st_mode):
        return _File(name, None, "It is not a file.", seen)
    too_large = f"It is larger than {LARGEST_FILE // 1024} KB."
    if status.st_size > LARGEST_FILE:
        return _File(name, None, too_large, seen)
    try:
        # O_NONBLOCK: a pipe put here since the look above must not hold the thread.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with open(os.open(name, flags, dir_fd=inbox), "rb") as opened:
            # Taken before reading, so that a change made during it is noticed later.
            seen = _identity(os.fstat(opened.fileno()))
            content = opened.read(LARGEST_FILE + 1)
    except FileNotFoundError:
        return None
    except OSError as error:
        return _File(name, None, f"It cannot be read: {error.strerror}", seen)
    if content is None:
        return _File(name, None, "It is not a file.", seen)
    if len(content) > LARGEST_FILE:
        return _File(name, None, too_large, seen)
    try:
        return _File(name, content.decode("utf-8"), None, seen)
    except UnicodeDecodeError:
        return _File(name, None, "It is not UTF-8 text.", seen)


def _unchanged(message: _File, inbox: int) -> bool:
    try:
        status = os.stat(message.name, dir_fd=inbox, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return _identity(status) == message.seen


def _free_name(name: str, folder: int) -> str:
    """Return name, or if it is taken, name with the first number that is not."""
    candidate = name
    number = 1
    while True:
        try:
            os.stat(candidate, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return candidate
        number += 1
        # Shortened, so that a very long name still has room for the number.
        stem, ending = os.path.splitext(name)
        candidate = f"{stem[:50]} {number}{ending[:10]}"


def _create_hidden(folder: int) -> tuple[str, int]:
    """Create an empty hidden file, and return its name and descriptor."""
    name = f".retep-{os.urandom(8).hex()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    return name, os.open(name, flags, 0o600, dir_fd=folder)


def _prove_writable(folder: int) -> None:
    name, descriptor = _create_hidden(folder)
    os.close(descriptor)
    os.unlink(name, dir_fd=folder)


def _write_whole(name: str, text: str, folder: int) -> None:
    """Write a hidden file and rename it, so that no reader sees half of it."""
    temporary, descriptor = _create_hidden(folder)
    try:
        with open(descriptor, "wb") as opened:
            opened.write(text.encode("utf-8", errors="replace"))
            # Otherwise a power cut could leave an empty file under the final name.
            opened.flush()
            os.fsync(opened.fileno())
        try:
            os.rename(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
        except OSError as error:
            # The folder took the file, so it is this name that is in trouble.
            reason = error.strerror or str(error)
            raise EntryError(f"{name} cannot be written: {reason}") from error
    except (OSError, EntryError):
        try:
            os.unlink(temporary, dir_fd=folder)
        except OSError:
            pass  # The first error says more.
        raise
