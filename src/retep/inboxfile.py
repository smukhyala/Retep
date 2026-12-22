"""Reads one job file. What it says is data: nothing in it is run or used as a path."""

from dataclasses import dataclass

from retep.models import JobRequest

ORIGIN = "icloud"  # of every job that a job file makes
SUBMISSION_PREFIX = "icloud:"  # before a file's ID, in the database


@dataclass
class Submit:
    """Asks for a job."""

    id: str  # as in the file
    request: JobRequest  # with ORIGIN, and SUBMISSION_PREFIX + id as its submission_id


@dataclass
class Cancel:
    """Asks for a job to be stopped, or never to start."""

    id: str  # of this file, not of what it cancels
    target: str  # a submission's ID, as in its file, or a job's ID


class InboxFileError(ValueError):
    """A job file makes no sense. The message is one line to show.

    id is the file's ID if that much is valid. The file can then be refused under it.
    """

    def __init__(self, message: str, id: str | None = None):
        super().__init__(message)
        self.id = id


def parse(text: str) -> Submit | Cancel:
    """Return what a job file asks for. Raises InboxFileError."""
    raise NotImplementedError
