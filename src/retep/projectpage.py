"""projects <name>: all that Retep knows of one project, on one page, and what to type next.

It is for the person, so it also has the to-dos that came from mail or a course. An agent gets
the smaller part that context.read returns.
"""

import shlex
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import quote

from rich.console import Console, Group
from rich.text import Text

from retep import client, context, github, jobcommands, paths, sessionscommand, status, waiting
from retep.jobinput import STILL_LOOKING
from retep.jobstore import JobStore
from retep.models import Fact, Job, Project
from retep.redact import redact
from retep.render import DAY, STALE_SECONDS, add_section, age, ago, clean, first_line, grid, job_state, last_activity, telling_ending
from retep.store import Store
from retep.todocommands import order, rows_of

MAX_SHOWN = 5
MAX_TODOS = 8


def read(name: str, now: float) -> dict:
    """Return the page as plain values. Raises ValueError for a name nobody knows."""
    known = context.gather(name, Path("/"))
    project = known.project
    path = paths.location() / "retep.db"
    facts = []
    problems = []
    store = Store(path, read_only=True)
    try:
        for fact in store.facts():
            if fact.project_id == project.id:
                facts.append(fact)
        for error in store.errors():
            if error.project_id == project.id:
                problems.append(f"{error.collector}: {error.message}")
        refreshed_at = store.refreshed_at()
    finally:
        store.close()
    jobs = JobStore(path, read_only=True)
    try:
        allowed, _ = jobs.permission(project.id)
    finally:
        jobs.close()
    pulls = []
    for job in known.jobs:
        if job.pull_request and not job.has_landed() and job.state != "cancelled":
            pulls.append({"url": job.pull_request, "job": job.id, "task": _task(job)})
    page = {
        "project": project.name, "kind": project.kind, "path": str(project.path),
        "missing": project.missing or project.hidden, "allowed": allowed,
        "on_github": github.repository_of(project.remote_hint) is not None,
        "refreshed_at": refreshed_at, "last_active": status._last_active(project, facts, now),
        "head": None, "worktrees": [], "next_task": None, "commits": [], "latest": None, "changed": None,
        "pulls": pulls, "todos": sorted(known.todos, key=order), "notes": known.notes,
        "jobs": _jobs(known.jobs, now), "session": _session(project, now), "problems": problems,
    }
    _add_facts(page, facts)
    return page


def _add_facts(page: dict, facts: list[Fact]) -> None:
    """Put what the last look at the project's folder found on the page."""
    own = str(paths.location()) + "/"
    for fact in facts:
        if fact.kind == "git.head":
            page["head"] = fact.value
        elif fact.kind == "git.commit":
            page["commits"].append(fact.value)
        elif fact.kind == "git.latest":
            page["latest"] = fact.value
        elif fact.kind == "git.worktree":
            # Those of Retep's own jobs show as jobs.
            if fact.value["dirty"] and not fact.value["path"].startswith(own):
                page["worktrees"].append(fact.value)
        elif fact.kind == "docs.task" and page["next_task"] is None:
            page["next_task"] = fact.value
        elif fact.kind == "files.recent":
            if page["changed"] is None or fact.value["at"] > page["changed"]["at"]:
                page["changed"] = fact.value


def _jobs(jobs: list[Job], now: float) -> list[dict]:
    """Return the last jobs. One that cannot go on without the person is there however old it is."""
    found = []
    for job in jobs:
        waits = job.state in ("needs_approval", "interrupted")
        if len(found) < MAX_SHOWN or waits:
            told = waiting.add_to({"id": job.id, "state": job.state, "ending": job.ending})
            state = job_state(told, now)
            if job.has_landed():
                state = "merged"
            found.append(
                {
                    "id": job.id, "task": _task(job), "agent": job.done_by(), "state": state,
                    "at": job.finished_at or job.created_at, "command": _command_for(job, told["used_up"] is not None, now),
                }
            )
    return found


def _command_for(job: Job, used_up: bool, now: float) -> str | None:
    """Return the command by which the person answers a job that waits for them, or lately failed."""
    if used_up:
        return f"retep resume {job.id} --after-reset"
    if job.state == "failed" and (job.finished_at or 0) > now - DAY and not job.has_landed():
        return f"retep jobs {job.id}"
    if telling_ending(job.state, job.ending) == "question":
        return f"retep jobs {job.id}"
    if job.state == "needs_approval":
        return f"retep approve {job.id}"
    if job.state == "interrupted":
        return f"retep resume {job.id}"
    if job.state == "succeeded" and job.changed_files and job.branch and not job.pull_request and not job.has_landed():
        return f"retep review {job.id}"
    return None


def _task(job: Job) -> str:
    return first_line(redact(job.prompt), 80)


def _session(project: Project, now: float) -> dict | None:
    """Return the person's last conversation with an agent there, and what they asked last."""
    for session in sessionscommand.recent(sessionscommand.LIST_DAYS, now):
        if sessionscommand._where(session, [project]) != project.name:
            continue
        try:
            _, asked = sessionscommand.ends(session.agent, session.file)
        except OSError:
            continue
        if asked:
            return {
                "id": sessionscommand.short_id(session.file), "agent": session.agent, "at": session.at,
                "asked": first_line(redact(asked), 90),
            }
    return None


def render_page(page: dict, now: float) -> Group:
    """Lay out the page. What there is nothing of is left out."""
    parts = [Text(f"\n{clean(page['project'])}  {clean(_short(page['path']))}", style="bold")]
    about = []
    if page["head"] is not None:
        about.append(clean(page["head"]["branch"]))
    about.append(last_activity(page["last_active"], now))
    if page["refreshed_at"] is None:
        about.append("Retep has not looked at it yet")
    elif now - page["refreshed_at"] > STALE_SECONDS:
        about.append(f"as of {age(page['refreshed_at'], now)}")
    parts.append(Text(" · ".join(about), style="dim"))
    if page["missing"]:
        parts.append(Text("\nIts folder is not there any more, or Retep no longer looks in it.", style="yellow"))
    _add(parts, "UNFINISHED", _unfinished(page))
    commits = []
    latest = page["latest"]
    if latest is not None and (not page["commits"] or latest["at"] > page["commits"][0]["at"]):
        where = clean(latest["branch"] or "no branch")
        commits.append((ago(latest["at"], now), f"{first_line(latest['subject'], 80)} · on {where}"))
    for commit in page["commits"]:
        commits.append((ago(commit["at"], now), first_line(commit["subject"], 80)))
    _add(parts, "LAST COMMITS", commits[:MAX_SHOWN])
    if page["changed"] is not None and not commits:
        _add(parts, "LAST CHANGE", [(ago(page["changed"]["at"], now), clean(page["changed"]["path"]))])
    pulls = []
    for pull in page["pulls"]:
        pulls.append((clean(pull["url"]), f"{pull['task']} · job {clean(pull['job'])}"))
    _add(parts, "PULL REQUESTS OF JOBS, NOT SEEN MERGED", pulls)
    _add(parts, "TO DO", rows_of(page["todos"][:MAX_TODOS], now), len(page["todos"]) - MAX_TODOS, "todo all")
    notes = []
    for note in reversed(page["notes"][-MAX_SHOWN:]):
        text = clean(note["text"]) + (" · every project" if note["project_id"] is None else "")
        notes.append((str(note["id"]), text))
    _add(parts, "NOTES FOR AGENTS", notes, len(page["notes"]) - MAX_SHOWN, "remember " + _name(page))
    jobs = []
    for job in page["jobs"]:
        jobs.append((clean(job["id"]), job["state"], f"{job['task']} · {clean(job['agent'])}, {ago(job['at'], now)}"))
    _add(parts, "LAST JOBS", jobs)
    if page["session"] is not None:
        session = page["session"]
        _add(parts, "YOUR LAST SESSION", [(session["agent"], ago(session["at"], now), session["asked"])])
    for problem in page["problems"]:
        parts.append(Text(f"\nProblem with {clean(problem)}", style="yellow"))
    _add(parts, "NEXT", _next(page))
    return Group(*parts)


def _add(parts: list, title: str, rows: list[tuple[str, ...]], more: int = 0, command: str = "") -> None:
    if rows:
        add_section(parts, title, grid(rows))
        if more > 0:
            parts.append(Text(f"  and {more} more: retep {command}", style="dim"))


def _unfinished(page: dict) -> list[tuple[str, str]]:
    """Return what was begun in the project's folders and not committed or pushed."""
    rows = []
    head = page["head"]
    if head is not None:
        if head["dirty"]:
            rows.append((clean(head["branch"]), f"{head['dirty']} uncommitted"))
        if head["unpushed"]:
            rows.append((clean(head["branch"]), f"{head['unpushed']} unpushed"))
    for worktree in page["worktrees"]:
        place = clean(_short(worktree["path"]))
        rows.append((clean(worktree["branch"]), f"{worktree['dirty']} uncommitted · {place}"))
    task = page["next_task"]
    if task is not None:
        rows.append(("next in " + clean(task["file"]), first_line(task["text"], 80)))
    return rows


def _next(page: dict) -> list[tuple[str, str]]:
    """Return the commands that go on from here, and what each does."""
    name = _name(page)
    rows = []
    for job in page["jobs"]:
        if job["command"] is not None and len(rows) < 3:
            meaning = {
                "review": "look at what it changed", "approve": "answer what it asks for", "resume": "go on with it",
                "jobs": "see why it failed", "--after-reset": "go on with it once its plan has reset",
            }
            words = job["command"].split()
            rows.append((job["command"], meaning.get(words[-1]) or meaning[words[1]]))
    if page["session"] is not None:
        rows.append((f"retep sessions {clean(page['session']['id'])}", "go on with your last session"))
    if page["missing"]:
        rows.append((f"retep projects relink {name} <new path>", "if it moved"))
        return rows
    if page["on_github"]:
        rows.append((f"retep github {name}", "every pull request, and its checks"))
    if not page["allowed"]:
        rows.append((f"retep projects allow {name}", "let agents work here"))
    elif page["kind"] == "git":
        rows.append((f'retep run {name} "<task>"', "give an agent a job"))
    else:
        rows.append((f'retep run {name} "<question>" --profile read', "let an agent look"))
    return rows


def _name(page: dict) -> str:
    return shlex.quote(clean(page["project"]))


def _short(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home) :] if path.startswith(home + "/") else path


def _look_for(name: str) -> str | None:
    """Have the daemon look once more for a project that is not known.

    Return what it says if that is not over yet. Else the caller sees what came of it.
    """
    try:
        client.Client().get("/projects/setup?name=" + quote(name, safe=""))
    except client.DaemonUnavailable:
        return None
    except client.RequestFailed as error:
        if str(error).startswith(STILL_LOOKING):
            return str(error)
    return None


def run_page(name: str, as_json: bool) -> int:
    """Show one project, after looking again if the facts are over a minute old."""
    commands = jobcommands._commands()
    try:
        try:
            context.gather(name, Path("/"))  # A wrong name need not wait for that.
        except ValueError:
            unfinished = _look_for(name)
            if unfinished is not None:
                raise ValueError(unfinished) from None
            context.gather(name, Path("/"))
        commands.fresh_status(client.Client(), say=True)
        now = time.time()
        page = read(name, now)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        print(clean(error), file=sys.stderr)
        return 1
    if as_json:
        jobcommands._print_json(page)
    else:
        Console().print(render_page(page, now))
    return 0
