"""Runs jobs: submits, launches, follows, stops and resumes them."""

from retep.config import Config
from retep.jobstore import JobStore
from retep.models import Job, JobEvent, JobRequest
from retep.store import Store


class JobError(ValueError):
    """A request about a job cannot be done. The message is one line, fit to show."""


class Runner:
    """Owns every running job. Its methods take whole job IDs, and may be called at any time."""

    def __init__(self, store: Store, jobs: JobStore, config: Config):
        """Prepare to run jobs. Nothing starts before start()."""
        raise NotImplementedError

    def start(self) -> None:
        """Settle what happened while Retep was away, then follow jobs in the background."""
        raise NotImplementedError

    def close(self) -> None:
        """Stop following. Running jobs continue."""
        raise NotImplementedError

    def submit(self, request: JobRequest) -> tuple[Job, bool]:
        """Queue a job and return it, and whether it is new. Raises ValueError if refused."""
        raise NotImplementedError

    def stop(self, job_id: str) -> Job:
        """Cancel a queued or running job. A finished one stays as it is."""
        raise NotImplementedError

    def resume(self, job_id: str, message: str | None, agent: str | None = None) -> Job:
        """Queue a finished job for another attempt."""
        raise NotImplementedError

    def approve(self, job_id: str) -> Job:
        """Grant the profile a job asked for to one more attempt, and queue it."""
        raise NotImplementedError

    def refuse(self, job_id: str) -> Job:
        """Deny what a job asked for. It ends as failed, with its work kept."""
        raise NotImplementedError

    def events(self, job_id: str, after: int = 0) -> list[JobEvent]:
        """Return a job's events with a number above after, in order."""
        raise NotImplementedError
