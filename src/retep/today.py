"""One screen for the day, and what to do first. Rules choose that: no model is asked.

Each source is asked at the same time. One that fails is named, and the rest still shows.
"""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

from rich.console import Console, Group
from rich.text import Text

from retep import canvascommands, client, commands, docommand, github, todocommands
from retep.render import (
    DAY, add_section, ago, clean, due_rows, event_rows, first_line, grid, mail_rows, primary,
    state_name,
)

GOOGLE_TIMEOUT = 60
DUE_DAYS = 3
MISSING_DAYS = 7
REVIEW_DAYS = 7  # finished work older than this is no longer brought up
MAX_ROWS = 6
MAX_FIRST = 3


def read() -> tuple[dict, dict]:
    """Return the answer of each source by name, and what went wrong by name."""
    daemon = client.Client()
    # This one also starts nothing else when the daemon is away: its error is the answer.
    jobs = daemon.get("/jobs")["jobs"]
    asked = {
        "projects": lambda: commands.fresh_status(client.Client()),
        "google": lambda: client.Client().post("/google/refresh", timeout=GOOGLE_TIMEOUT),
        "canvas": canvascommands.fresh_assignments,
        "github": github.my_pulls,
        "todos": lambda: client.Client().get("/todos")["items"],
    }
    waiting = {}
    found = {"jobs": jobs}
    problems = {}
    with ThreadPoolExecutor(max_workers=len(asked)) as pool:
        for name, ask in asked.items():
            waiting[name] = pool.submit(ask)
        for name, answer in waiting.items():
            try:
                found[name] = answer.result()
            except (client.DaemonUnavailable, client.RequestFailed, github.GitHubError) as error:
                problems[name] = str(error)
    if found.get("canvas", {}).get("error"):
        problems["canvas"] = found["canvas"]["error"]
    for account in found.get("google", {}).get("accounts", []):
        if account["error"] is not None:
            problems[account["account"]] = account["error"]
    return found, problems


def pick(found: dict, now: float) -> dict:
    """Choose what belongs on the screen, from what the sources say."""

    def begin(event: dict) -> float:
        return event["start"]

    events = []
    for event in sorted(found.get("google", {}).get("events", []), key=begin):
        if event["end"] > now and event["start"] < now + DAY:
            events.append(event)
    due = []
    for assignment in found.get("canvas", {}).get("assignments", []):
        due_at = assignment["due_at"]
        if due_at is None:
            continue
        late = assignment["missing"] and now - MISSING_DAYS * DAY < due_at < now
        if late or now <= due_at < now + DUE_DAYS * DAY:
            due.append(assignment)
    mail = []
    for message in primary(found.get("google", {}).get("mail", [])):
        if message["important"]:
            mail.append(message)
    jobs = []
    finished = []
    for job in found["jobs"]:
        if job["state"] in ("needs_approval", "interrupted"):
            jobs.append(job)
        elif job["state"] == "succeeded" and job.get("changed_files") and not job.get("pull_request"):
            if job["finished_at"] > now - REVIEW_DAYS * DAY:
                finished.append(job)
    jobs += finished
    todos = []
    for item in found.get("todos", []):
        # Canvas has its own list here.
        if item["source"] != "canvas" and item["due"] is not None and item["due"] < now + DUE_DAYS * DAY:
            todos.append(item)
    return {
        "events": events,
        "todos": sorted(todos, key=todocommands.order),
        "due": due,
        "mail": mail,
        "jobs": jobs,
        "pulls": found.get("github", []),
        "projects": found.get("projects", {}).get("active", []),
    }


def first_items(chosen: dict, now: float) -> list[dict]:
    """Return up to three things to do first, most pressing first.

    Each is {"text", "kind", "about"}: about is the event, assignment, job, pull request or
    project it came from, by which `do` acts on it.
    """

    def when(assignment: dict) -> float:
        return assignment["due_at"]

    things = []

    def add(to: list, text: str, kind: str, about: dict) -> None:
        to.append({"text": text, "kind": kind, "about": about})

    for event in chosen["events"]:
        if not event["all_day"] and now < event["start"] < now + 3600:
            minutes = max(1, round((event["start"] - now) / 60))
            add(things, f"Get ready for {first_line(event['title'], 60)}, in {minutes} min", "event", event)
    later = []
    for assignment in sorted(chosen["due"], key=when):
        text = f"{first_line(assignment['name'], 60)} for {clean(assignment['course'])}"
        if assignment["due_at"] < now:
            add(later, f"See if you can still hand in {text}", "assignment", assignment)
        elif assignment["due_at"] < now + DAY:
            add(things, f"Finish {text}, due within a day", "assignment", assignment)
        else:
            add(later, f"Start {text}", "assignment", assignment)
    for item in chosen["todos"]:
        words = todocommands.due_words(item["due"], now)
        text = f"{first_line(item['title'], 70)} ({words})"
        add(things if item["due"] < now + DAY else later, text, "todo", item)
    for job in chosen["jobs"]:
        job_id = clean(job["id"])
        verb = "Answer"
        command = "jobs"
        if job["state"] == "succeeded":
            verb = "Review"
            command = "review"
        add(things, f"{verb} job {job_id} in {clean(job['project_name'])}: retep {command} {job_id}", "job", job)
    for pull in chosen["pulls"]:
        name = f"{clean(pull['repository'])} #{pull['number']}"
        if pull["checks"] in ("FAILURE", "ERROR"):
            add(things, f"Fix the failing checks of {name}", "pull", pull)
        elif pull["review"] == "CHANGES_REQUESTED":
            add(things, f"Answer the review of {name}", "pull", pull)
        elif pull["review"] == "APPROVED":
            add(things, f"Merge {name}, which is approved", "merge", pull)
    things += later
    if not things and chosen["projects"]:
        project = chosen["projects"][0]
        add(things, f"Go on with {clean(project['name'])}, where you worked last", "project", {"name": project["name"]})
    return things[:MAX_FIRST]


def first_things(chosen: dict, now: float) -> list[str]:
    """Return the words of first_items."""
    texts = []
    for item in first_items(chosen, now):
        texts.append(item["text"])
    return texts


def render_today(chosen: dict, problems: dict, now: float) -> Group:
    """Lay out the day."""
    day = time.localtime(now)
    parts = [Text(f"\n{time.strftime('%A', day)}, {day.tm_mday} {time.strftime('%B', day)}", style="bold")]
    things = first_things(chosen, now)
    if things:
        rows = []
        for number, thing in enumerate(things, 1):
            rows.append((f"{number}.", thing))
        add_section(parts, "DO FIRST", grid(rows))
        parts.append(Text("  Act on one: retep do 1", style="dim"))
    pulls = []
    for pull in chosen["pulls"]:
        name = f"{clean(pull['repository'])} #{pull['number']}"
        pulls.append((name, github.state_of(pull), f"{first_line(pull['title'], 70)} · {ago(pull['updated_at'], now)}"))
    jobs = []
    for job in chosen["jobs"]:
        jobs.append((clean(job["id"]), clean(job["project_name"]), state_name(job["state"])))
    projects = []
    for project in chosen["projects"]:
        projects.append((clean(project["name"]), "last activity " + ago(project["last_active"], now)))
    sections = (
        ("NEXT 24 HOURS", event_rows(chosen["events"], now, with_day=True), "calendar"),
        ("TO DO", todocommands.rows_of(chosen["todos"], now), "todo all"),
        ("DUE SOON", due_rows(chosen["due"], now), "assignments"),
        ("IMPORTANT MAIL", mail_rows(chosen["mail"], now), "mail"),
        ("JOBS THAT NEED YOU", jobs, "jobs"),
        ("YOUR OPEN PULL REQUESTS", pulls, "github"),
        ("ACTIVE PROJECTS", projects, "status"),
    )
    for title, rows, command in sections:
        if rows:
            add_section(parts, title, grid(rows[:MAX_ROWS]))
            if len(rows) > MAX_ROWS:
                parts.append(Text(f"  and {len(rows) - MAX_ROWS} more: retep {command}", style="dim"))
    for name, problem in problems.items():
        parts.append(Text(f"\nProblem with {clean(name)}: {clean(problem)}", style="yellow"))
    return Group(*parts)


def run_today(args: list[str], as_json: bool) -> int:
    """today: show the day on one screen."""
    if args:
        raise commands.UsageError("today [--json]")
    if sys.stderr.isatty():
        print("Looking at your calendar, mail, courses and projects…", file=sys.stderr)
    found, problems = read()
    now = time.time()
    chosen = pick(found, now)
    docommand.keep(first_items(chosen, now), now)
    if as_json:
        commands._print_json({**chosen, "first": first_things(chosen, now), "problems": problems})
    else:
        Console().print(render_today(chosen, problems, now))
    return 0
