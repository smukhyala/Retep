"""Starts, recognises and stops the processes of jobs."""

from dataclasses import dataclass
from pathlib import Path


@dataclass
class ProcessRecord:
    """A process. The start time tells it from a later one that was given the same ID."""

    pid: int
    started_at: float


def identify(pid: int) -> ProcessRecord:
    """Return the record of a process that is running now."""
    raise NotImplementedError


def is_alive(record: ProcessRecord) -> bool:
    """Say whether this very process is still running."""
    raise NotImplementedError


def stop_tree(record: ProcessRecord, grace: float = 5) -> None:
    """End the process, its group and all descendants, by force after grace seconds."""
    raise NotImplementedError


def start_supervisor(attempt_folder: Path) -> ProcessRecord:
    """Start the supervisor of an attempt in its own session, so that it outlives Retep."""
    raise NotImplementedError
