"""status yesterday: what happened since the start of yesterday, a line or two for each project.

Git is asked itself, because the stored facts have only the last few commits.
"""

import re
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from rich.console import Console, Group
from rich.text import Text

from retep import jobcommands, paths, todo, waiting
from retep.gitio import GitError, run_git
from retep.jobstore import JobStore
from retep.models import Project
from retep.redact import redact
from retep.render import add_section, clean, first_line, grid, job_state
from retep.store import Store
from retep.todostore import TodoStore

AT_ONCE = 8  # repositories asked at the same time
MAX_NAMED = 2  # merged work, jobs and to-dos named in a line; the others are counted
LENGTH = 60
ENDED = ["succeeded", "failed", "needs_approval", "cancelled"]


def since(now: float) -> float:
    """Return when yesterday began, on this Mac's clock."""
    day = datetime.fromtimestamp(now).date() - timedelta(days=1)
    return datetime(day.year, day.month, day.day).timestamp()


def read(now: float) -> dict:
    """Return {"since", "projects", "problems"}, the project with the latest work first.

    A project is {"name", "at", "commits", "merged", "jobs", "todos", "canvas"}: lists, newest first, of
    {"title", "at"}. todos are those the person ticked off, and canvas is work that is no longer open
    there: handed in, or taken down. For jobs also "id", "state" and "used_up", as the daemon has them.
    Its name is None for the to-dos of no project.
    """
    start = since(now)
    path = paths.location() / "retep.db"
    store = Store(path, read_only=True)
    try:
        projects = store.projects()
    finally:
        store.close()
    found = {}
    names = {}
    problems = []

    def add(name: str | None, what: str, title: str, at: float, **more) -> None:
        empty = {"name": name, "at": 0.0, "commits": [], "merged": [], "jobs": [], "todos": [], "canvas": []}
        entry = found.setdefault(name, empty)
        entry[what].append({"title": title, "at": at, **more})
        entry["at"] = max(entry["at"], at)

    jobs = JobStore(path, read_only=True)
    try:
        every_job = jobs.own_jobs_in(ENDED)
    finally:
        jobs.close()
    for project in projects:
        names[project.id] = project.name
    taken = set()
    for job in every_job:
        name = names.get(job.project_id, job.project_name)
        task = first_line(redact(job.prompt), LENGTH)
        if job.has_landed() and job.landed_at >= start:
            add(name, "merged", task, job.landed_at)
            taken.add((job.project_id, job.branch))
            if job.pull_request is not None:
                taken.add((job.project_id, "#" + job.pull_request.rpartition("/")[2]))
        if (job.finished_at or 0) >= start:
            told = waiting.add_to({"id": job.id, "state": job.state})
            add(name, "jobs", task, job.finished_at, id=job.id, state=job.state, used_up=told["used_up"])
    asked = []
    for project in projects:
        if project.kind == "git" and not project.missing and not project.hidden and (project.path / ".git").exists():
            asked.append(project)
    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        answers = []
        for project in asked:
            answers.append((project, pool.submit(_commits, project, start)))
        for project, answer in answers:
            try:
                commits = answer.result()
            except GitError as error:
                problems.append(f"{project.name}: {error}")
                continue
            for commit in commits:
                if not commit["is_merge"]:
                    add(project.name, "commits", commit["subject"], commit["at"])
                    continue
                title = merged_title(commit["subject"], commit["body"])
                if title is not None and (project.id, title.split(" ")[0]) not in taken:  # A job's work is told by its task.
                    add(project.name, "merged", title, commit["at"])
    todos = TodoStore(path, read_only=True)
    try:
        for item in todos.items("done"):
            if (item["finished_at"] or 0) >= start and not todo.was_undated(item):
                add(item["project"], "canvas" if item["moved_by"] == "canvas" else "todos", item["title"], item["finished_at"])
    finally:
        todos.close()

    def when(entry: dict) -> float:
        return entry["at"]

    def latest(entry: dict) -> tuple:
        return entry["name"] is None, -entry["at"]

    for entry in found.values():
        for what in ("commits", "merged", "jobs", "todos", "canvas"):
            entry[what].sort(key=when, reverse=True)
    return {"since": start, "projects": sorted(found.values(), key=latest), "problems": problems}


def _commits(project: Project, start: float) -> list[dict]:
    """Return the commits since a time on every branch but Retep's own, newest first."""
    tips = []
    commit = None
    for field in run_git(project.path, ["worktree", "list", "--porcelain", "-z"]).split("\0"):
        if field.startswith("HEAD "):
            commit = field.removeprefix("HEAD ")
        elif field == "detached" and commit is not None:
            # An agent's own copy is often on no branch.
            tips.append(commit)
    args = ["log", f"--since={int(start)}", "--no-show-signature", "--ignore-missing", "-z"]
    args += ["--format=%ct%x1f%P%x1f%s%x1f%b", "--exclude=retep/*", "--branches", *tips]
    found = []
    for record in run_git(project.path, args).split("\0"):
        fields = record.split("\x1f", 3)
        if len(fields) != 4:
            continue
        at, parents, subject, body = fields
        found.append(
            {"at": float(at), "is_merge": " " in parents, "subject": redact(subject), "body": redact(body)}
        )
    return found


def merged_title(subject: str, body: str) -> str | None:
    """Return what a merge commit brought into the main branch, or None if it is only an update."""
    pull = re.match(r"Merge pull request #(\d+) ", subject)
    if pull:
        title = body.strip().split("\n")[0]
        return f"#{pull[1]} {title}".strip()
    # Git names the branch that was merged into, unless that is the main one.
    branch = re.fullmatch(r"Merge branch '([^']+)'", subject)
    return None if branch is None else branch[1]


def render_yesterday(found: dict, now: float) -> Group:
    """Lay out up to two lines for each project: what is in git, then jobs and to-dos."""
    day = datetime.fromtimestamp(found["since"])
    title = f"SINCE YESTERDAY, {day.strftime('%A').upper()} {day.day} {day.strftime('%B').upper()}"
    parts = []
    rows = []
    has_jobs = False
    for project in found["projects"]:
        in_git = []
        commits = project["commits"]
        if commits:
            count = "1 commit" if len(commits) == 1 else f"{len(commits)} commits, the last"
            in_git.append(f'{count} "{first_line(commits[0]["title"], LENGTH)}"')
        if project["merged"]:
            in_git.append("merged " + _named(project["merged"]))
        others = []
        by_state = {}
        for job in project["jobs"]:
            by_state.setdefault(job_state(job, now), []).append(job)
            has_jobs = True
        for state, some in by_state.items():
            others.append(f"{'job' if len(some) == 1 else 'jobs'} {state}: {_named(some)}")
        if project["todos"]:
            others.append(f"ticked off: {_named(project['todos'])}")
        if project["canvas"]:
            others.append(f"no longer open on Canvas: {_named(project['canvas'])}")
        lines = []
        for line in (in_git, others):
            if line:
                lines.append(" · ".join(line))
        name = "no project" if project["name"] is None else clean(project["name"])
        rows.append((name, "\n".join(lines)))
    add_section(parts, title, grid(rows) if rows else Text("  Nothing that Retep can see."))
    for problem in found["problems"]:
        parts.append(Text(f"\nProblem with {clean(problem)}", style="yellow"))
    if rows:
        job_hint = "A job: retep jobs <id> · " if has_jobs else ""
        parts.append(Text(f"\n{job_hint}All about one: retep projects <name> · Your week: retep todo week", style="dim"))
    return Group(*parts)


def _named(things: list[dict]) -> str:
    """Name the first few, and count the others."""
    shown = []
    for thing in things[:MAX_NAMED]:
        about = f" ({clean(thing['id'])})" if "id" in thing else ""
        shown.append(first_line(thing["title"], LENGTH) + about)
    text = ", ".join(shown)
    if len(things) > MAX_NAMED:
        text += f" and {len(things) - MAX_NAMED} more"
    return text


def run_yesterday(as_json: bool) -> int:
    """status yesterday: print it."""
    now = time.time()
    try:
        found = read(now)
    except (OSError, RuntimeError, sqlite3.Error) as error:
        print(f"What Retep stored cannot be read: {clean(error)}", file=sys.stderr)
        return 1
    if as_json:
        jobcommands._print_json(found)
    else:
        Console().print(render_yesterday(found, now))
    return 0
