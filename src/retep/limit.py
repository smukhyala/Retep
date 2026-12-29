"""The most new tokens that a job may use, over all its agents and since its last plan."""

from retep.config import Config
from retep.jobstore import JobStore
from retep.models import Job

ENDING = "limit"  # Job.ending of a job that was stopped for this
STOPPED = "It stopped at your limit."
NO_APPROVAL = (
    "Job {id} has used all the tokens it may, so no agent would start. To go on with a fresh limit:"
    ' retep approve {id}, type refuse, and then retep resume {id} "<message>"'
)


def of(job: Job, config: Config) -> int:
    """Return how many new tokens a job may use: what the person said for it, or else the setting."""
    return config.job_tokens if job.token_limit is None else job.token_limit


def is_reached(jobs: JobStore, job: Job, config: Config) -> bool:
    """Say whether a job has used what it may. What nobody could count does not count."""
    used = jobs.counted_tokens(job.id)
    return used is not None and used >= of(job, config)
