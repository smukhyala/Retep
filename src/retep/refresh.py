"""Runs discovery and collectors, and stores the results."""

from pathlib import Path

from retep.config import Config
from retep.store import Store


def refresh(config: Config, store: Store, session_dirs: list[Path]) -> None:
    """Bring the store up to date. One failing collector does not stop the others."""
    raise NotImplementedError
