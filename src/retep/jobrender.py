"""Lays out jobs for the terminal. Its input is the JSON described in jobroutes.

Job text is untrusted. As in render, it only reaches Text objects, after clean().
"""

import shlex
import time

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

from retep.render import age, clean, first_line, state_name

MAX_FILES = 50
# How much of a failed command's output the log shows.
OUTPUT_LINES = 5


def render_jobs(jobs: list[dict], now: float) -> RenderableType:
    """Return a table of jobs, in the order given. jobs is "jobs" from GET /jobs."""
    if not jobs:
        return Text("No jobs yet. Start one with: retep run <project> <task>")
    table = Table("Job", "Project", "State", "Age", "Agent", "Task", box=None)
    for job in jobs:
        table.add_row(
            Text(clean(job["id"]), style="cyan"),
            Text(clean(job["project_name"])),
            Text(state_name(job["state"])),
            Text(age(job["created_at"], now)),
            Text(clean(job["agent"])),
            Text(first_line(job["prompt"]), overflow="fold"),
        )
    return table


def render_job(job: dict, now: float) -> RenderableType:
    """Return one job with its report, branch, changed files and next step.

    job is "job" from GET /jobs/{id}.
    """
    title = f"job {clean(job['id'])} · {clean(job['project_name'])} · {state_name(job['state'])}"
    parts = [Text(title, style="bold")]
    _add_section(parts, "Task", _text_lines(job["prompt"]))
    parts.append(Text(""))
    parts.extend(_fact_lines(job, now))
    report = job["report"]
    if report is not None:
        lines = _text_lines(report["summary"])
        if report["reason"]:
            lines.append("reason: " + clean(report["reason"]))
        if report["requested_profile"]:
            lines.append("asks for: " + clean(report["requested_profile"]))
        _add_section(parts, f"Report ({state_name(report['outcome'])})", lines)
    changed = job["changed_files"]
    if changed:
        lines = []
        for path in changed[:MAX_FILES]:
            lines.append(clean(path))
        if len(changed) > MAX_FILES:
            lines.append(f"and {len(changed) - MAX_FILES} more")
        _add_section(parts, f"Changed files ({len(changed)})", lines)
    steps = _next_steps(job)
    if steps:
        _add_section(parts, "Next", steps)
    return Group(*parts)


def render_event(event: dict) -> Text:
    """Return one event of GET /jobs/{id}/events for the log."""
    kind = event["kind"]
    data = event["data"]
    exit_code = data.get("exit_code")
    lines = _text_lines(event["text"])
    if not lines:
        lines = [""]
    if kind == "setup":
        lines[0] = "setup: " + lines[0]
    elif kind == "command":
        lines[0] = "$ " + lines[0]
    elif kind == "file":
        lines[0] = f"{clean(data.get('change', 'change'))} {lines[0]}"
    elif kind not in ("started", "message", "usage", "finished"):
        lines[0] = f"{clean(kind)}: {lines[0]}"
    if exit_code is not None and exit_code != 0:
        lines[-1] = f"{lines[-1]} (exit {clean(exit_code)})"
        if kind == "command":
            lines.extend(_text_lines(data.get("output", ""))[-OUTPUT_LINES:])
    clock = time.strftime("%H:%M", time.localtime(event["at"]))
    text = Text()
    text.append(clock + "  ", style="dim")
    # Later lines start under the first, past the time.
    text.append(("\n" + " " * 7).join(lines), style="dim" if kind == "usage" else "")
    return text


def _text_lines(value: str) -> list[str]:
    """Split text into its lines, each made safe to show."""
    lines = []
    for line in value.strip("\n").split("\n"):
        lines.append(clean(line))
    if lines == [""]:
        return []
    return lines


def _fact_lines(job: dict, now: float) -> list[Text]:
    """Say who runs the job, when, and where its work is."""
    summary = [clean(job["agent"]), clean(job["profile"])]
    summary.append("submitted " + age(job["created_at"], now))
    if job["finished_at"] is not None:
        summary.append("finished " + age(job["finished_at"], now))
    lines = [" · ".join(summary)]
    if job["base_commit"] is not None:
        start = clean(job["base_commit"][:7])
        if job["base_ref"] is not None and job["base_ref"] != job["base_commit"]:
            start = f"{clean(job['base_ref'])} at {start}"
        lines.append("started from " + start)
    if job["branch"] is not None:
        lines.append("branch " + clean(job["branch"]))
    if job["worktree"] is not None:
        lines.append("worktree " + clean(job["worktree"]))
    left_out = job["uncommitted"]
    if left_out == 1:
        lines.append("1 uncommitted change in the main folder was not included")
    elif left_out:
        lines.append(f"{left_out} uncommitted changes in the main folder were not included")
    if job["note"]:
        lines.append("note: " + clean(job["note"]))
    if job["error"]:
        lines.append("error: " + clean(job["error"]))
    result = []
    for line in lines:
        result.append(Text(line))
    return result


def _next_steps(job: dict) -> list[str]:
    """Say what can be done with the job now."""
    job_id = clean(job["id"])
    state = job["state"]
    steps = []
    if state in ("queued", "running"):
        steps.append(f"Watch it: retep logs {job_id} --follow")
        steps.append(f"Stop it: retep stop {job_id}")
        return steps
    if job["changed_files"] and job["base_commit"] and job["branch"]:
        command = f"git diff {shlex.quote(clean(job['base_commit']))} {shlex.quote(clean(job['branch']))}"
        steps.append(f"Review it, in the project folder: {command}")
    report = job["report"]
    if state == "needs_approval":
        if report is not None and report["requested_profile"]:
            steps.append(f"Decide: retep approve {job_id}")
        else:
            steps.append("Only you can do this. Do it yourself, then:")
            steps.append(f'retep resume {job_id} "<what you did>"')
    elif state == "interrupted":
        steps.append(f"Continue it: retep resume {job_id}")
    elif state in ("failed", "succeeded"):
        steps.append(f'Ask for more: retep resume {job_id} "<message>"')
    return steps


def _add_section(parts: list, title: str, lines: list[str]) -> None:
    """Add a titled block of indented lines."""
    parts.append(Text(""))
    parts.append(Text(title, style="bold"))
    for line in lines:
        parts.append(Text("  " + line))
