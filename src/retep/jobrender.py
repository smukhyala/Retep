"""Lays out jobs for the terminal. Its input is the JSON described in jobroutes."""

from rich.console import RenderableType
from rich.text import Text


def render_jobs(jobs: list[dict], now: float) -> RenderableType:
    """Return a table of jobs, in the order given. jobs is "jobs" from GET /jobs."""
    raise NotImplementedError


def render_job(job: dict, now: float) -> RenderableType:
    """Return one job with its report, branch, changed files and next step.

    job is "job" from GET /jobs/{id}.
    """
    raise NotImplementedError


def render_event(event: dict) -> Text:
    """Return one event of GET /jobs/{id}/events for the log."""
    raise NotImplementedError
