"""Moves that never replace anything, which os.rename does not promise.

os.rename silently replaces an empty folder, with its tags and access list, and any file.
"""

import ctypes
import os
import sys
from pathlib import Path

# From sys/stdio.h on macOS, and linux/fs.h.
MAC_SWAP, MAC_NEW = 0x2, 0x4
LINUX_NEW, LINUX_SWAP = 0x1, 0x2
MAC_HERE, LINUX_HERE = -2, -100  # AT_FDCWD


def move_new(source: Path, target: Path) -> None:
    """Move a file or folder in one step, or raise FileExistsError if anything is at target.

    Raises another OSError, and moves nothing, on a disk that cannot promise that.
    """
    _rename(source, target, MAC_NEW, LINUX_NEW)


def swap(one: Path, name: str, folder: int) -> None:
    """Exchange a file with the one of this name in an opened folder, so that neither is lost.

    That is one step. A link itself is exchanged, not what it leads to.
    """
    _rename(one, Path(name), MAC_SWAP, LINUX_SWAP, folder)


def _rename(source: Path, target: Path, on_mac: int, on_linux: int, folder: int | None = None) -> None:
    system = ctypes.CDLL(None, use_errno=True)
    before, after = os.fsencode(source), os.fsencode(target)
    here = MAC_HERE if sys.platform == "darwin" else LINUX_HERE
    there = here if folder is None else folder
    if sys.platform == "darwin":
        result = system.renameatx_np(here, before, there, after, ctypes.c_uint(on_mac))
    else:
        result = system.renameat2(here, before, there, after, ctypes.c_uint(on_linux))
    if result != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(source), None, str(target))
