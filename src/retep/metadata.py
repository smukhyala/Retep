"""What a file has beside its name and its bytes, which git does not keep."""

import ctypes
import os
import stat
import sys
from pathlib import Path

# macOS puts this on every file a program makes, to note which program. No person can set it.
OF_THE_SYSTEM = {"com.apple.provenance"}
NO_FOLLOW = 0x0001  # XATTR_NOFOLLOW, from sys/xattr.h
ACL_EXTENDED = 0x00000100  # ACL_TYPE_EXTENDED, from sys/acl.h
NO_ACL = 2  # ENOENT, which acl_get_link_np gives for a file without one
FLAGS_OF_THE_SYSTEM = 0x20 | 0x40  # UF_COMPRESSED and UF_TRACKED


def of(path: Path) -> dict:
    """Return a file's or folder's extended attributes, flags and whether it has an access list.

    Finder tags and comments are such attributes. A link is not followed. Raises OSError if any
    of it cannot be read.
    """
    found = {}
    for name in _names(path):
        if name not in OF_THE_SYSTEM:
            found[name] = _value(path, name)
    flags = getattr(path.lstat(), "st_flags", 0) & ~FLAGS_OF_THE_SYSTEM
    if flags:
        found["flags"] = flags
    if _has_acl(path):
        found["access list"] = True
    return found


def has_usual_mode(path: Path) -> bool:
    """Say whether a file or folder has the permissions that git gives it, so that none are lost."""
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return True
    return stat.S_IMODE(mode) in ((0o755, 0o700) if stat.S_ISDIR(mode) else (0o644, 0o755))


def _names(path: Path) -> list[str]:
    if sys.platform != "darwin":
        return os.listxattr(path, follow_symlinks=False)
    system = _system()
    target = os.fsencode(path)
    size = _checked(system.listxattr(target, None, ctypes.c_size_t(0), NO_FOLLOW), path)
    if size == 0:
        return []
    names = ctypes.create_string_buffer(size)
    size = _checked(system.listxattr(target, names, ctypes.c_size_t(size), NO_FOLLOW), path)
    found = []
    for name in names.raw[:size].split(b"\0"):
        if name:
            found.append(os.fsdecode(name))
    return found


def _value(path: Path, name: str) -> bytes:
    if sys.platform != "darwin":
        return os.getxattr(path, name, follow_symlinks=False)
    system = _system()
    target = os.fsencode(path)
    key = os.fsencode(name)
    size = _checked(system.getxattr(target, key, None, ctypes.c_size_t(0), 0, NO_FOLLOW), path)
    value = ctypes.create_string_buffer(size + 1)
    size = _checked(system.getxattr(target, key, value, ctypes.c_size_t(size), 0, NO_FOLLOW), path)
    return value.raw[:size]


def _has_acl(path: Path) -> bool:
    if sys.platform != "darwin":
        return False  # There, it is among the extended attributes.
    system = _system()
    found = system.acl_get_link_np(os.fsencode(path), ACL_EXTENDED)
    if found:
        system.acl_free(ctypes.c_void_p(found))
        return True
    if ctypes.get_errno() != NO_ACL:
        _checked(-1, path)
    return False


def _system() -> ctypes.CDLL:
    system = ctypes.CDLL(None, use_errno=True)
    system.listxattr.restype = ctypes.c_ssize_t
    system.getxattr.restype = ctypes.c_ssize_t
    system.acl_get_link_np.restype = ctypes.c_void_p
    return system


def _checked(answer: int, path: Path) -> int:
    if answer < 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(path))
    return answer
