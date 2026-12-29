"""Lays out jobs for the terminal. Its input is the JSON described in jobroutes.

Job text is untrusted. As in render, it only reaches Text objects, after clean().
"""

import shlex
import time

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

from retep.models import SETUP_FAILED, start_name
from retep.render import age, clean, done_by, first_line, job_state, state_name, telling_ending, when
from retep.team import recap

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
QUESTION = ("Read the question", "jobs")
# What each heading of a report begins with that is not of the latest run.
EARLIER = "From the run before · "
# Whom to offer a job to when the plan of its agent is used up.
OTHER_AGENT = {"codex": "claude", "claude": "codex"}
# Beside a report, which stays as it was when the team ended.
TAKEN_OVER = "The work that this names as not in the result is settled: you took it over, or its branch is gone."
DISCARDED = "The work that this names as not in the result was discarded too."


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
            Text(done_by(job)),
            Text(first_line(job["prompt"]), overflow="fold"),
        )
    return table


def next_command(state: str, ending: str | None) -> tuple[str, str]:
    """Return what to do with a job that ended so, and the command for that."""
    if telling_ending(state, ending) == "question":
        return QUESTION  # An answer is no approval.
    return NEXT.get(state, NEXT["failed"])


def step_after(job_id: str, state: str, ending: str | None = None) -> str:
    """Return the one command to go on with once a job gets no more events."""
    words, command = next_command(state, ending)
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
    is_earlier = job.get("report_is_earlier", False)
    if report is not None:
        blocks = report_blocks(report, job.get("simple", True))
        # What it asks stays right under what is read first. A team's report begins with it.
        is_told = bool(job.get("is_team"))
        if report["reason"] and not is_told:
            blocks[0][1].append("reason: " + clean(report["reason"]))
        if report["requested_profile"] and not is_told:
            blocks[0][1].append("asks for: " + clean(report["requested_profile"]))
        for number, (heading, lines) in enumerate(blocks):
            # The first heading says when the work is not done.
            if heading == "Report" or (number == 0 and report["outcome"] != "done"):
                heading = f"{heading} ({state_name(report['outcome'])})"
            if is_earlier:
                heading = EARLIER + heading
            _add_section(parts, heading, lines)
    settled = what_settled(job)
    if settled:
        parts.append(Text(f"\n{settled}"))
    if job.get("not_combined"):
        _add_section(parts, "Not in the result", [])
        parts.append(with_commands(not_combined_lines(job)))
    if job.get("ignored_by_git"):
        _add_section(parts, "Ignored by git", ignored_lines(job))
    changed = job["changed_files"]
    if changed:
        lines = []
        for path in changed[:MAX_FILES]:
            lines.append(clean(path))
        if len(changed) > MAX_FILES:
            lines.append(f"and {len(changed) - MAX_FILES} more")
        _add_section(parts, f"Changed files ({len(changed)})", lines)
    steps = next_steps(job, now)
    if steps:
        _add_section(parts, "Next", [])
        parts.append(with_commands(steps))
    return Group(*parts)


def with_commands(steps: list[tuple[str, str]]) -> Group:
    """Lay out what can be done, each command whole on a line of its own, so that it can be copied.

    A command may be empty. Print it with crop=False, or a narrow window cuts the commands.
    """
    lines = []
    for label, command in steps:
        lines.append(indented(label))
        if command:
            lines.append(Text("    " + command, no_wrap=True, overflow="ignore"))
    return Group(*lines)


def not_combined_lines(job: dict) -> list[tuple[str, str]]:
    """Say where the work is that agents left and that is not in their team's, and what to do with it.

    Each is a sentence with its command, which may be empty. Where the report has the first
    already, only the second is said.
    """
    said = ""
    report = job["report"]
    if report is not None and not job.get("report_is_earlier", False):
        said = f"{report.get('eli5') or ''} {report['summary']}"
    lines = []
    for entry in job["not_combined"]:
        if not is_named(entry, said):
            lines.append((f"The work of {clean(entry['name'])}. It is {clean(entry['place'])}.", ""))
        # With a merge, git and so Retep knows afterwards that it was taken, also if it clashed.
        if entry["can_merge"]:
            words = f"To take the work of {clean(entry['name'])}, in the project folder:"
            lines.append((words, f"git merge {clean(entry['branch'] or entry['commit'])}"))
    if job["worktree"] is not None:
        drop = f"To drop all work of this team: retep review {clean(job['id'])}, then discard."
        if job["changed_files"] and not has_landed(job):
            drop += " Merge what you want to keep first."
        lines.append((drop, ""))
    return lines


def what_settled(job: dict) -> str | None:
    """Say what became of work that a team's report names as outside the result, or return None.

    None is also for a report that names no such work, or work that is still there to take.
    """
    if job["report"] is None or job.get("report_is_earlier", False) or job.get("not_combined") != []:
        return None
    if not job.get("is_team") or not recap.names_left_work(job["report"]["summary"]):
        return None
    is_discarded = job["state"] == "cancelled" and job["worktree"] is None and job["branch"] is None
    return DISCARDED if is_discarded else TAKEN_OVER


def ignored_lines(job: dict) -> list[str]:
    """Name the files of a team's agents that git ignores, and where they are."""
    lines = []
    for told in job["ignored_by_git"]:
        lines.append(clean(told))
    return lines


def is_named(entry: dict, said: str) -> bool:
    """Say whether a text names the branch or commit of an entry of copies.not_combined."""
    return (entry["branch"] or entry["commit"]) in said


def shown_error(job: dict) -> str:
    """Return a job's error as it is stored, or "" where the report of its team tells of it."""
    error = (job["error"] or "").strip()
    report = job["report"]
    if job.get("is_team") and report is not None and not job.get("report_is_earlier", False):
        if is_covered(error, f"{report.get('eli5') or ''} {report['summary']}"):
            return ""
    return error


def is_covered(error: str, said: str) -> bool:
    """Say whether the report of a team tells of an error, in the same words or in better ones."""
    return bool(said.strip()) and (error in said or error in recap.WHY.values())


def report_blocks(report: dict, simple: bool) -> list[tuple[str, list[str]]]:
    """Return a report as headings with their lines, the one to read first first.

    A report without a simple explanation is its summary alone, under "Report".
    """
    summary = _text_lines(report["summary"])
    explanation = report.get("eli5") or ""
    if not clean(explanation).strip():
        return [("Report", summary)]
    short = ("In short", _text_lines(explanation.strip()))
    decisions = decision_lines(report.get("decisions") or [])
    blocks = [short] if simple else [("Report", summary), short]
    if decisions:
        blocks.append(("Decisions", decisions))
    if simple:
        blocks.append(("In detail", summary))
    return blocks


def decision_lines(decisions: list[dict]) -> list[str]:
    """Return each decision of a report as one line, what was decided before why."""
    lines = []
    for decision in decisions:
        sentences = []
        for words in (decision.get("what", ""), decision.get("why", "")):
            sentence = clean(words).strip()
            if sentence and not sentence.endswith((".", "!", "?", "…")):
                sentence += "."
            if sentence:
                sentences.append(sentence)
        if sentences:
            lines.append(" ".join(sentences))
    return lines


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
    """Name a job's agent, or its team, with the agent and model if they were chosen."""
    if job.get("is_team"):
        agent, model = clean(job.get("chosen_agent") or job["agent"]), job.get("model")
        if job.get("chosen_agent"):
            return f"team ({agent}, {clean(model)})" if model else f"team ({agent})"
        # The other agents of the team have models of their own.
        return f"team ({clean(model)} for {agent})" if model else "team"
    if job.get("model"):
        return f"{clean(job['agent'])} ({clean(job['model'])})"
    return clean(job["agent"])


def _fact_lines(job: dict, now: float) -> list[RenderableType]:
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
            start = f"{clean(start_name(job['base_ref']))} at {start}"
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
    result = []
    for line in lines:
        result.append(Text(line))
    error = shown_error(job)
    if error:
        # It can be the agent's reason, so what wraps stays to the right of the label.
        row = Table.grid()
        row.add_column(no_wrap=True)
        row.add_column(overflow="fold")
        row.add_row(Text("error: "), Text(clean(error)))
        result.append(row)
    return result


def next_steps(job: dict, now: float) -> list[tuple[str, str]]:
    """Say what can be done with the job now, each with its command, which may be empty."""
    job_id = clean(job["id"])
    state = job["state"]
    steps = []
    if job.get("parent_id"):
        steps.append(("It is part of a team's job. Watch that:", f"retep watch {clean(job['parent_id'])}"))
        steps.append(("See all output of this agent, with setup:", f"retep logs {job_id} --raw"))
        return steps
    if job.get("waits_until"):
        steps.append(("Start it now instead:", f"retep resume {job_id}"))
        steps.append(("Stop it for good, so that it cannot be resumed:", f"retep stop {job_id}"))
        return steps
    if state in ("queued", "running"):
        steps.append(("Watch it:", f"retep watch {job_id}"))
        steps.append(("Stop it:", f"retep stop {job_id}"))
        return steps
    # A failed job offers its log below.
    if state != "failed" and SETUP_FAILED in (job["note"] or ""):
        steps.append(("See why setup failed:", f"retep logs {job_id} --raw"))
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
        if other is not None and job.get("is_team"):
            # Only a new plan can give every role to another agent.
            command = f'retep resume {job_id} "<message>" --agent {other}'
            steps.append((f"Or have {other} go on now, and say what to do next:", command))
        elif other is not None and job["base_commit"] is not None:
            steps.append((f"Or hand it to {other} now:", f"retep resume {job_id} --agent {other}"))
        return steps
    report = job["report"]
    ending = telling_ending(state, job.get("ending"))
    if state == "needs_approval":
        if report is not None and report["requested_profile"]:
            steps.append(("Decide:", f"retep approve {job_id}"))
        elif ending == "question":
            steps.append(("Answer it:", f'retep resume {job_id} "<your answer>"'))
        else:
            command = f'retep resume {job_id} "<what you did>"'
            steps.append(("Only you can do this. Do it yourself, then:", command))
    elif state == "interrupted":
        steps.append(("Continue it:", f"retep resume {job_id}"))
        steps.append(("Drop it, and keep its work:", f"retep stop {job_id}"))
    elif state == "failed" and job.get("is_team"):
        steps.append(("See what each agent did:", f"retep watch {job_id}"))
        if ending == "plan_used_up":
            # Else used_up says that there is still a reset to wait for.
            steps.append(("Go on with what is left:", f"retep resume {job_id}"))
        elif not is_cleared(job):
            label = "Go on, and say what to do differently:"
            if ending == "limit":
                label = "Go on with a fresh limit, and say what to do next:"
            steps.append((label, f'retep resume {job_id} "<message>"'))
    elif state in ("failed", "succeeded"):
        if state == "failed":
            steps.append(("See all output, with setup:", f"retep logs {job_id} --raw"))
            if not is_cleared(job):
                label = "Try again, with a message if you like:"
                if ending == "limit":
                    label = "Go on with a fresh limit, with a message if you like:"
                steps.append((label, f"retep resume {job_id}"))
        elif not is_cleared(job):
            steps.append(("Ask for more:", f'retep resume {job_id} "<message>"'))
    return steps


def _add_section(parts: list, title: str, lines: list[str]) -> None:
    """Add a titled block of indented lines."""
    parts.append(Text(""))
    parts.append(Text(title, style="bold"))
    for line in lines:
        parts.append(indented(line))


def indented(line: str, style: str = "") -> RenderableType:
    """Return a line that stays inside its indent where it wraps, so it cannot pass for Retep's."""
    if not line:
        return Text("  ")  # Padding would drop an empty line.
    return Padding(Text(line, style=style), (0, 0, 0, 2), expand=False)
