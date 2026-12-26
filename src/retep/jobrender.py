"""Lays out jobs for the terminal. Its input is the JSON described in jobroutes.

Job text is untrusted. As in render, it only reaches Text objects, after clean().
"""

import shlex
import time

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.table import Table
from rich.text import Text

from retep.render import age, clean, first_line, job_state, state_name, when

MAX_FILES = 50
# How much of a failed command's output the log shows.
OUTPUT_LINES = 5
# Below this width, as on a phone, a job takes two lines instead of a table row.
TABLE_WIDTH = 80
COMMIT_LENGTH = 12
# What to do with a job, by the state it ended in, and the command for that.
NEXT = {
    "succeeded": ("Review it", "review"),
    "failed": ("Show it", "jobs"),
    "needs_approval": ("Decide", "approve"),
    "interrupted": ("Continue it", "resume"),
}
# Whom to offer a job to when the plan of its agent is used up.
OTHER_AGENT = {"codex": "claude", "claude": "codex"}


def render_jobs(jobs: list[dict], now: float) -> RenderableType:
    """Return a list of jobs, in the order given. jobs is "jobs" from GET /jobs."""
    if not jobs:
        return Text("No jobs yet. Start one with: retep run <project> <task>")
    return _JobList(jobs, now)


class _JobList:
    """Jobs as a table, or as short lines where a table would cut IDs and states."""

    def __init__(self, jobs: list[dict], now: float):
        self.jobs = jobs
        self.now = now

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        if options.max_width < TABLE_WIDTH:
            yield _job_lines(self.jobs, self.now)
        else:
            yield _job_table(self.jobs, self.now)


def _job_lines(jobs: list[dict], now: float) -> Group:
    parts = []
    for job in jobs:
        head = Text(clean(job["id"]), style="cyan")
        head.append(f" · {job_state(job, now)} · {age(job['created_at'], now)}", style="default")
        parts.append(head)
        parts.append(Text(f"{clean(job['project_name'])}: {first_line(job['prompt'])}"))
        parts.append(Text(""))
    return Group(*parts[:-1])


def _job_table(jobs: list[dict], now: float) -> Table:
    table = Table(box=None)
    table.add_column("Job", no_wrap=True)
    table.add_column("Project", overflow="fold")
    table.add_column("State", no_wrap=True)
    table.add_column("Age", no_wrap=True)
    table.add_column("Agent")
    table.add_column("Task")
    for job in jobs:
        table.add_row(
            Text(clean(job["id"]), style="cyan"),
            Text(clean(job["project_name"])),
            Text(job_state(job, now)),
            Text(age(job["created_at"], now)),
            Text(clean(job["agent"])),
            Text(first_line(job["prompt"]), overflow="fold"),
        )
    return table


def step_after(job_id: str, state: str) -> str:
    """Return the one command to go on with once a job gets no more events."""
    words, command = NEXT.get(state, NEXT["failed"])
    return f"{words}: retep {command} {job_id}"


def render_job(job: dict, now: float) -> RenderableType:
    """Return one job with its report, branch, changed files and next step.

    job is "job" from GET /jobs/{id}. Print it with crop=False: its commands are single lines
    of any length, so that the terminal wraps them and they are copied whole.
    """
    title = f"job {clean(job['id'])} · {clean(job['project_name'])} · {job_state(job, now)}"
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
    steps = _next_steps(job, now)
    if steps:
        _add_section(parts, "Next", [])
        for label, command in steps:
            parts.append(Text("  " + label))
            if command:
                parts.append(Text("    " + command, no_wrap=True, overflow="ignore"))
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
    elif kind == "setup_started":
        lines[0] = "setup started: " + lines[0]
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


def has_landed(job: dict) -> bool:
    """Say of a job as the daemon gives it what models.Job.has_landed says."""
    return job.get("landed_at") is not None and job["landed_at"] >= (job["finished_at"] or 0)


def is_cleared(job: dict) -> bool:
    """Say of a job as the daemon gives it what models.Job.is_cleared says."""
    return job.get("worktree") is None and job.get("branch") is not None


def agent_name(job: dict) -> str:
    """Name a job's agent, with the model if one was chosen."""
    if job.get("model"):
        return f"{clean(job['agent'])} ({clean(job['model'])})"
    return clean(job["agent"])


def _fact_lines(job: dict, now: float) -> list[Text]:
    """Say who runs the job, when, and where its work is."""
    summary = [agent_name(job), clean(job["profile"])]
    if job["origin"] == "icloud":
        summary.append("from phone")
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
        landed = " · its work is merged" if has_landed(job) else ""
        lines.append("branch " + clean(job["branch"]) + landed)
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


def _next_steps(job: dict, now: float) -> list[tuple[str, str]]:
    """Say what can be done with the job now, each with its command, which may be empty."""
    job_id = clean(job["id"])
    state = job["state"]
    steps = []
    if job.get("waits_until"):
        steps.append(("Start it now instead:", f"retep resume {job_id}"))
        steps.append(("Stop it for good, so that it cannot be resumed:", f"retep stop {job_id}"))
        return steps
    if state in ("queued", "running"):
        steps.append(("Watch it:", f"retep logs {job_id} --follow"))
        steps.append(("Stop it:", f"retep stop {job_id}"))
        return steps
    if job["changed_files"] and job["base_commit"] and job["branch"]:
        steps.append(("Review it, test it, and make a pull request:", f"retep review {job_id}"))
        start = shlex.quote(clean(job["base_commit"])[:COMMIT_LENGTH])
        command = f"git diff {start} {shlex.quote(clean(job['branch']))}"
        steps.append(("Or compare it yourself, in the project folder:", command))
    used_up = job.get("used_up")
    if used_up:
        label = "Have it go on by itself after the reset:"
        if used_up["resets_at"] is not None:
            label = f"Have it go on by itself after the reset, {when(used_up['resets_at'], now)}:"
        steps.append((label, f"retep resume {job_id} --after-reset"))
        other = OTHER_AGENT.get(used_up["agent"])
        # Claude Code takes no jobs without a repository.
        if other is not None and job["base_commit"] is not None:
            steps.append((f"Or hand it to {other} now:", f"retep resume {job_id} --agent {other}"))
        return steps
    report = job["report"]
    if state == "needs_approval":
        if report is not None and report["requested_profile"]:
            steps.append(("Decide:", f"retep approve {job_id}"))
        else:
            command = f'retep resume {job_id} "<what you did>"'
            steps.append(("Only you can do this. Do it yourself, then:", command))
    elif state == "interrupted":
        steps.append(("Continue it:", f"retep resume {job_id}"))
        steps.append(("Drop it, and keep its work:", f"retep stop {job_id}"))
    elif state in ("failed", "succeeded"):
        if state == "failed":
            steps.append(("See all output, with setup:", f"retep logs {job_id} --raw"))
            if not is_cleared(job):
                steps.append(("Try again, with a message if you like:", f"retep resume {job_id}"))
        elif not is_cleared(job):
            steps.append(("Ask for more:", f'retep resume {job_id} "<message>"'))
    return steps


def _add_section(parts: list, title: str, lines: list[str]) -> None:
    """Add a titled block of indented lines."""
    parts.append(Text(""))
    parts.append(Text(title, style="bold"))
    for line in lines:
        parts.append(Text("  " + line))
