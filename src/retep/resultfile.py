"""Renders results for the phone as Markdown, without secrets."""

from retep.models import Job


def render(job: Job) -> str:
    """Return the text of results/<job-id>.md, which depends only on the job."""
    raise NotImplementedError


def render_refusal(submission_id: str, reason: str) -> str:
    """Return the text of results/refused-<id>.md, given the ID as in the job file."""
    raise NotImplementedError
