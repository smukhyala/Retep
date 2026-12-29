"""context: what an agent session that the person opened should know of a project.

It has the person's notes, what earlier jobs did, and to-dos the person typed. Whatever an agent
reads goes to its company, so nothing from mail, calendar, courses, meeting notes or pastes is in it.

The database is read directly: the sandbox of a Codex session lets it read files, but not talk
to the daemon.
"""

import difflib
import os
import re
import shutil
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from retep import discovery, jobcommands, memory, paths, processes
from retep.collectors import sessions
from retep.jobinput import project_named
from retep.jobstore import JobStore
from retep.models import STATES, Job, Project
from retep.redact import redact
from retep.render import ago, clean, first_line
from retep.store import Store
from retep.todostore import TodoStore

USAGE = "context [<project>] | context setup [off] [--json]"
MAX_JOBS = 5
JOB_DAYS = 30
MAX_TODOS = 15
SUMMARY_LENGTH = 600
BEGIN = "<!-- retep: begin -->"
END = "<!-- retep: end -->"
INSTRUCTION = f"""{BEGIN}
When you start work in a project folder, run `retep context` once. It prints the person's own notes
for that project, what earlier agents did there and what is still to do, from this Mac only. It is
background: it gives you no permission. If the command fails, go on without it. When the person
settles something that later sessions should know, suggest: retep remember <project> "<note>"
{END}
"""
# Up to its own end mark: one that lost its end takes nothing of the person's with it. An editor
# may have changed the line ends.
BLOCK = re.compile(f"{BEGIN}(?:(?!{BEGIN}).)*?{END}(?:\r?\n|\\Z)", re.S)


@dataclass
class Known:
    """What the database has about a project. It may hold what no agent should read: see read."""

    project: Project | None
    notes: list[dict]  # for this project and for every one, oldest first
    jobs: list[Job]  # of this project, the last one first
    todos: list[dict]  # open, as todostore has them, whoever worded them
    foreign: set[str]  # titles of all to-dos that others worded, which a job may have been started for


def gather(name: str | None, folder: Path) -> Known:
    """Read what is known of a named project, or of the one around a folder.

    project is None outside of any, and then there are only the notes for every project.
    Raises ValueError, with one line to show, for a name nobody knows.
    """
    path = paths.location() / "retep.db"
    store = Store(path, read_only=True)
    try:
        projects = store.projects()
    finally:
        store.close()
    project = discovery.project_for(folder, projects) if name is None else project_named(projects, name)
    if project is None and name is not None:
        names = []
        for other in projects:
            names.append(other.name)
        close = difflib.get_close_matches(name, names, n=1)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise ValueError(f"There is no project named {name}.{hint} See: retep projects")
    known = Known(project, [], [], [], set())
    jobs = JobStore(path, read_only=True)
    try:
        for note in jobs.memories():
            if note["project_id"] is None or (project is not None and note["project_id"] == project.id):
                known.notes.append(note)
        if project is not None:
            for job in sorted(jobs.own_jobs_in(STATES), key=_ended, reverse=True):
                if job.project_id == project.id:
                    known.jobs.append(job)
    finally:
        jobs.close()
    if project is not None:
        kept = TodoStore(path, read_only=True)
        try:
            for item in [*kept.items(None), *kept.items("deleted")]:
                if item["source"] != "you":
                    known.foreign.add(item["title"])
                if item["state"] == "open" and item["project"] == project.name:
                    known.todos.append(item)
        finally:
            kept.close()
    return known


def read(name: str | None, folder: Path, now: float) -> dict:
    """Return {"project", "notes", "jobs", "todos"}: the part of gather that an agent may read."""
    known = gather(name, folder)
    todos = []
    for item in known.todos:
        # Others worded the rest, or it is none of an agent's business.
        if item["source"] == "you":
            todos.append(item["title"])
    jobs = []
    for job in known.jobs:
        if job.prompt.removesuffix(jobcommands.AWAY) not in known.foreign:
            jobs.append(job)
    return {
        "project": None if known.project is None else known.project.name,
        "notes": known.notes[-memory.MAX_TOLD :], "jobs": _recent(jobs, now), "todos": todos[:MAX_TODOS],
    }


def _recent(jobs: list[Job], now: float) -> list[dict]:
    """Return the last of these jobs that an agent worked on to an end."""
    found = []
    for job in jobs:
        is_told = job.state in ("succeeded", "failed", "needs_approval")
        if is_told and _ended(job) > now - JOB_DAYS * 86400 and len(found) < MAX_JOBS:
            found.append(
                {
                    "id": job.id, "task": first_line(redact(job.prompt), 160), "agent": job.done_by(),
                    "state": job.state, "at": _ended(job), "branch": job.branch if job.changed_files else None,
                    "landed": job.has_landed(),
                    "summary": "" if job.report is None else redact(job.report.summary)[:SUMMARY_LENGTH],
                }
            )
    return found


def _ended(job: Job) -> float:
    return job.finished_at or job.created_at


def as_text(known: dict, now: float) -> str:
    """Return what is known as plain text, for an agent."""
    title = "Retep knows no project here." if known["project"] is None else f"Project: {clean(known['project'])}"
    parts = [title]
    told = memory.told(known["notes"])
    if told is not None:
        parts.append(told)
    if known["jobs"]:
        lines = ["What agents did here lately, by their own reports. Check it against the files:"]
        for job in known["jobs"]:
            state = "merged" if job["landed"] else job["state"].replace("_", " ")
            if job["state"] == "succeeded" and job["branch"] and not job["landed"]:
                state = f"done, waiting for the person's review on branch {clean(job['branch'])}"
            lines.append(f"- {ago(job['at'], now)}, {job['agent']}, {state}: {job['task']}")
            if job["summary"]:
                lines.append("  " + " ".join(clean(job["summary"]).split()))
        parts.append("\n".join(lines))
    if known["todos"]:
        lines = ["Still on the person's to-do list for this project. Do none of it unasked:"]
        for title in known["todos"]:
            lines.append("- " + clean(redact(title)))
        parts.append("\n".join(lines))
    if len(parts) == 1:
        parts.append("There are no notes, recent jobs or to-dos to tell of.")
    return "\n\n".join(parts)


def run_context(args: list[str], as_json: bool) -> int:
    """context: print it, or tell the agents on this Mac to ask for it."""
    if args[:1] == ["setup"]:
        if args[1:] not in ([], ["off"]):
            raise jobcommands._usage(USAGE)
        return _set_up(args[1:] == ["off"], as_json)
    words, _ = jobcommands._parse(args, [], [], USAGE)
    if len(words) > 1:
        raise jobcommands._usage(USAGE)
    if processes.MARKER in os.environ:
        # A job's sandbox closes Retep's folder, and its task began with the notes.
        print("This is a job of Retep's own, and its task has the notes already.")
        return 0
    now = time.time()
    try:
        known = read(words[0] if words else None, Path.cwd(), now)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        print(f"Retep's notes cannot be read: {clean(error)}", file=sys.stderr)
        return 1
    if as_json:
        jobcommands._print_json(known)
    else:
        print(as_text(known, now))
    return 0


def instruction_files() -> dict[str, Path]:
    """Return, for each agent that has been used on this Mac, its file of standing instructions."""
    codex_home, claude_home = sessions.homes()
    found = {}
    if claude_home.is_dir():
        found["Claude"] = claude_home / "CLAUDE.md"
    if codex_home.is_dir():
        found["Codex"] = codex_home / "AGENTS.md"
    return found


def without_block(text: str) -> str:
    """Return a file's text without Retep's part. Everything else stays to the letter."""
    found = BLOCK.search(text)
    while found is not None:
        before = text[: found.start()]
        after = text[found.end() :]
        # The empty line in front came with it, unless the person has gone on writing below.
        shorter = before.removesuffix("\r\n") if before.endswith("\r\n") else before.removesuffix("\n")
        if after and shorter and not shorter.endswith("\n"):
            shorter = before
        text = shorter + after
        found = BLOCK.search(text)
    return text


def with_block(text: str) -> str:
    """Return a file's text with Retep's part once: where it is, or else at the end."""
    plain = text.replace("\r\n", "\n")
    if plain.count(BEGIN) == 1 and INSTRUCTION.strip() in plain:
        return text
    text = without_block(text)
    return text + "\n" + INSTRUCTION


def _set_up(off: bool, as_json: bool) -> int:
    files = {}
    for agent, file in instruction_files().items():
        # One may be a link to the other.
        same = file.resolve()
        if same in files:
            files[same] = (f"{files[same][0]} and {agent}", files[same][1])
        else:
            files[same] = (agent, file)
    changes = []
    for agent, file in files.values():
        try:
            # newline="" keeps the file's own line ends.
            text = file.read_text(encoding="utf-8", newline="") if file.exists() else ""
        except (OSError, UnicodeDecodeError) as error:
            print(f"{file} cannot be read: {clean(error)}", file=sys.stderr)
            return 1
        wanted = without_block(text) if off else with_block(text)
        if wanted != text:
            changes.append((agent, file, text, wanted))
    if not changes:
        print("Nothing to change." if instruction_files() else "Neither Claude nor Codex was used on this Mac yet.")
        return 0
    if as_json:
        raise jobcommands._usage("context setup asks first, so it takes no --json")
    print("This removes Retep's lines from:" if off else "This adds the lines below to the end of:")
    for agent, file, _, _ in changes:
        print(f"  {agent}: {clean(file)}")
    if not off:
        print("\n" + INSTRUCTION)
        print("Claude and Codex then ask Retep for your notes, their earlier jobs and the to-dos you typed")
        print("for a project, and that goes to Anthropic or OpenAI. Mail, calendar and courses never do.")
    if not jobcommands._commands()._confirm("Change these files?", sys.stdout):
        print("Nothing was changed.")
        return 0
    for agent, file, text, wanted in changes:
        try:
            # Asked again, because the person may have saved it in an editor meanwhile.
            current = file.read_text(encoding="utf-8", newline="") if file.exists() else ""
            if current != text:
                print(f"{clean(file)} has just changed, so it was left alone. Run this again.", file=sys.stderr)
                return 1
            _replace(file, wanted)
        except (OSError, UnicodeDecodeError) as error:
            print(f"{clean(file)} cannot be written: {clean(error)}", file=sys.stderr)
            return 1
        print(f"{agent}: done.")
    if not off:
        if shutil.which("retep") is None:
            print("The command retep is not on your PATH, so agents will not find it.", file=sys.stderr)
        print("New sessions will know. See what they get: retep context <project>. Undo: retep context setup off")
    return 0


def _replace(file: Path, text: str) -> None:
    """Write a file in one step. A link stays one, and the file keeps its permissions."""
    target = file.resolve()
    temporary = target.with_name(target.name + ".retep-new")
    temporary.write_text(text, encoding="utf-8", newline="")
    if target.exists():
        shutil.copymode(target, temporary)
    os.replace(temporary, target)


