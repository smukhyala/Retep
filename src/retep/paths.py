"""Locations of everything Retep stores."""

import os
from pathlib import Path


def home() -> Path:
    """Return Retep's private folder, creating it with mode 0700."""
    override = os.environ.get("RETEP_HOME")
    if override:
        folder = Path(override)
    else:
        folder = Path.home() / ".retep"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def db_path() -> Path:
    """Return the database file's location."""
    return home() / "retep.db"


def socket_path() -> Path:
    """Return the daemon socket's location."""
    return home() / "retep.sock"
