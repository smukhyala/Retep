"""Renders results for the phone as Markdown, without secrets.

Text from job files and agents is indented as a block of code, so that no viewer follows a
link or loads an image that it names.
"""

import time
from collections.abc import Callable

from retep import snapshot, waiting
from retep.jobrender import EARLIER
from retep.models import Job, start_name
from retep.redact import redact
from retep.render import clean, job_state, state_name, telling_ending

MAX_FILES = 100
COMMIT_LENGTH = 12


def render(job: Job, clock: Callable = time.localtime) -> str:
    """Return the text of results/<job-id>.md, which depends only on the job, what is known
    of its agent's plan, and the time zone.

    With time.gmtime as the clock, the time zone does not count.
    """
    parts = [f"# Job {job.id}: {_state(job)}", "\n".join(_facts(job, clock))]
    report = job.report
    if report is not None:
        # When the last attempt ended is not known here, so of one agent only the state tells it.
        start = EARLIER if snapshot.report_is_earlier(job, job.finished_at) else ""
        _add_section(parts, f"{start}Report: {state_name(report.outcome)}", report.summary)
        if report.reason:
            _add_section(parts, f"{start}Reason", report.reason)
        if report.requested_profile:
            _add_section(parts, f"{start}Asks for", report.requested_profile)
    if job.error:
        _add_section(parts, "Error", job.error)
    if job.note:
        _add_section(parts, "Note", job.note)
    if job.changed_files:
        names = []
        for name in job.changed_files[:MAX_FILES]:
            names.append(clean(name))
        left_out = len(job.changed_files) - MAX_FILES
        if left_out > 0:
            names.append(f"and {left_out} more")
        _add_section(parts, f"Changed files ({len(job.changed_files)})", "\n".join(names))
    parts.append("## Next")
    parts.append(_next_step(job))
    # Last, because it can be long, and the person knows it.
    _add_section(parts, "Task", job.prompt)
    return "\n\n".join(parts) + "\n"


def render_refusal(submission_id: str, reason: str) -> str:
    """Return the text of results/refused-<id>.md, given the ID as in the job file."""
    parts = [f"# Refused: {clean(submission_id)}"]
    _add_section(parts, "Reason", reason)
    parts.append("Nothing was started for this file. To try again, send a new one with a new ID.")
    return "\n\n".join(parts) + "\n"


def render_unreadable(name: str, problem: str) -> str:
    """Return the text of results/unreadable-<digest>.md, given the name of a file."""
    parts = ["# A job file could not be read"]
    _add_section(parts, "File", name)
    _add_section(parts, "Problem", problem)
    parts.append("Nothing was started for it. Retep moves such files to inbox/unreadable.")
    return "\n\n".join(parts) + "\n"


def _state(job: Job) -> str:
    """Return what to call the state of a job, as every screen does.

    When it would go on or could is left out: that depends on the time.
    """
    if job.state == "failed" and waiting.ended_so(job.id):
        return "plan used up"
    return job_state({"state": job.state, "ending": job.ending}, 0.0)


def _facts(job: Job, clock: Callable) -> list[str]:
    lines = [
        f"- Project: {redact(clean(job.project_name))}",
        f"- Agent: {clean(job.done_by())}, profile {clean(job.profile)}",
        f"- Submitted: {_date(job.created_at, clock)}",
    ]
    if job.finished_at is not None:
        lines.append(f"- Finished: {_date(job.finished_at, clock)}")
    if job.base_commit is not None:
        start = clean(job.base_commit)[:COMMIT_LENGTH]
        if job.base_ref is not None and job.base_ref != job.base_commit:
            # As code, because a job file can choose this text.
            name = redact(clean(start_name(job.base_ref))).replace("`", "'")
            lines.append(f"- Started from: `{name}` at {start}")
        else:
            lines.append(f"- Started from commit: {start}")
    if job.uncommitted == 1:
        lines.append("- 1 uncommitted change in the main folder was not included")
    elif job.uncommitted:
        lines.append(
            f"- {job.uncommitted} uncommitted changes in the main folder were not included"
        )
    return lines


def _date(at: float, clock: Callable) -> str:
    return time.strftime("%Y-%m-%d %H:%M", clock(at))


def _add_section(parts: list[str], title: str, text: str) -> None:
    """Add a titled block of text that is not Retep's own."""
    lines = []
    for line in text.strip("\r\n").splitlines():
        lines.append(clean(line))
    # Cleaned first, because an invisible character could hide a secret from redact.
    # All at once, because a private key has many lines.
    shown = []
    for line in redact("\n".join(lines)).split("\n"):
        shown.append(("    " + line).rstrip())
    parts.append("## " + title)
    parts.append("\n".join(shown))


def _next_step(job: Job) -> str:
    """Say how to go on. A command is for the Mac: the phone's files cannot approve or resume."""
    where = "Open Retep on the Mac or over SSH"
    if job.state in ("queued", "running"):
        return "Nothing to do. This file changes when the job does."
    if telling_ending(job.state, job.ending) == "question":
        return f'{where}, then answer: `retep resume {job.id} "<your answer>"`'
    if job.state == "needs_approval":
        if job.report is not None and job.report.requested_profile:
            return f"{where}, then: `retep approve {job.id}`"
        return (
            "Only you can do what it asks for. Do it, then open Retep on the Mac or over SSH:"
            f' `retep resume {job.id} "<what you did>"`'
        )
    if job.state == "interrupted":
        return f"{where}, then: `retep resume {job.id}`"
    return f"To see all of it: {where[0].lower()}{where[1:]}, then: `retep jobs {job.id}`"
