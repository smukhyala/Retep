"""Locations of everything Retep stores, and one spelling for every path."""

import ctypes
import os
import struct
import sys
from pathlib import Path

# From macOS's sys/attr.h.
ATTR_BIT_MAP_COUNT = 5
ATTR_CMN_FULLPATH = 0x08000000
FULL_PATH_BYTES = 4096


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


def db_path() -> Path:
    """Return the database file's location."""
    return home() / "retep.db"


def socket_path() -> Path:
    """Return the daemon socket's location."""
    return home() / "retep.sock"
