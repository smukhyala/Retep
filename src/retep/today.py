"""One screen for the day, and what to do first. Rules choose that: no model is asked.

Each source is asked at the same time. One that fails is named, and the rest still shows.
"""

import time
from concurrent.futures import ThreadPoolExecutor

from rich.console import Console, Group
from rich.text import Text

from retep import canvascommands, client, commands, docommand, github, goalcommands, googlecommands, todo, todocommands
from retep.collectors.google import confirmation
from retep.render import (
    DAY, add_due, add_ended_jobs, add_section, add_waiting_jobs, ago, clean, due_items, due_words, event_rows, first_line, grid,
    last_activity, mail_rows, next_day, primary,
)

GOOGLE_TIMEOUT = 60
START_DAYS = 3  # what is due later is shown, but not put first
MISSING_DAYS = 7
LATE_DAYS = 7  # a to-do that is later than this no longer comes first
PULL_DAYS = 30  # nor does a pull request that nobody touched for longer
MAX_ROWS = 6
MAX_FIRST = 3


def read(only: tuple[str, ...] | None = None) -> tuple[dict, dict]:
    """Return the answer of each source by name, and what went wrong by name.

    With only, no other source is asked, and no goals. Jobs and to-dos always are.
    """
    daemon = client.Client()
    # This one also starts nothing else when the daemon is away: its error is the answer.
    jobs = daemon.get("/jobs")["jobs"]
    asked = {
        "projects": lambda: commands.fresh_status(client.Client()),
        "google": lambda: googlecommands.fresh_google(GOOGLE_TIMEOUT),
        "canvas": canvascommands.fresh_assignments,
        "github": github.my_work,
    }
    waiting = {}
    found = {"jobs": jobs}
    problems = {}
    with ThreadPoolExecutor(max_workers=len(asked)) as pool:
        for name, ask in asked.items():
            if only is not None and name not in only:
                continue
            waiting[name] = pool.submit(ask)
        for name, answer in waiting.items():
            try:
                found[name] = answer.result()
            except github.NoGitHub:
                pass  # Somebody who does not use it need not read that every day.
            except (client.DaemonUnavailable, client.RequestFailed, github.GitHubError) as error:
                problems[name] = str(error)
    try:
        # Last, because what Canvas has just said changes the list.
        todos = daemon.get("/todos")
        found["todos"] = todos["items"]
        found["off_list"] = todos.get("off_list", [])
    except (client.DaemonUnavailable, client.RequestFailed) as error:
        problems["todos"] = str(error)
    if only is None:
        try:
            found["goals"] = daemon.get("/goals")["goals"]
        except (client.DaemonUnavailable, client.RequestFailed):
            found["goals_unread"] = True  # `goals` says what is wrong.
    if found.get("canvas", {}).get("error"):
        problems["canvas"] = found["canvas"]["error"]
    for account in found.get("google", {}).get("accounts", []):
        if account["error"] is not None:
            problems[account["account"]] = account["error"]
    return found, problems


def pick(found: dict, now: float) -> dict:
    """Choose what belongs on the screen, from what the sources say."""
    course_mail = found.get("google", {}).get("course_mail", [])
    todos = found.get("todos", [])
    own_days = {}
    for item in todos:
        if item["source"] == "canvas" and item["due"] != item["found_due"]:
            own_days[item["source_key"]] = item["due"]
    assignments = []
    due = []
    for assignment in found.get("canvas", {}).get("assignments", []):
        sent = confirmation(assignment["name"], course_mail) if assignment["elsewhere"] else None
        url = assignment.get("url")
        assignment = {
            **assignment,
            "submitted_at": None if sent is None else sent["at"],
            "off_list": url in found.get("off_list", []),
            "own_day": own_days.get(url),
        }
        assignments.append(assignment)
        due_at = own_days.get(url, assignment["due_at"])
        if due_at is None:
            continue
        late = (assignment["missing"] or url in own_days) and now - MISSING_DAYS * DAY < due_at < now
        if late or now <= due_at < now + START_DAYS * DAY:
            due.append(assignment)
    mail = []
    for message in primary(found.get("google", {}).get("mail", [])):
        if message["important"]:
            mail.append(message)
    jobs = []
    for job in found["jobs"]:
        if job["state"] in ("needs_approval", "interrupted"):
            jobs.append(job)
    jobs += found.get("projects", {}).get("to_review", [])
    work = found.get("github", {})
    return {
        "events": next_day(found.get("google", {}).get("events", []), now),
        "todos": pressing(todos, now),
        "due": due,
        "due_this_week": due_items(todos, assignments, now),
        "goals": goalcommands.pressing(found.get("goals", []), now),
        "goals_unread": found.get("goals_unread", False),
        "mail": mail,
        "jobs": jobs,
        "ended": found.get("projects", {}).get("ended", []),
        "pulls": work.get("pulls", []),
        "reviews": work.get("reviews", []),
        "issues": work.get("issues", []),
        "projects": found.get("projects", {}).get("active", []),
    }


def pressing(items: list[dict], now: float) -> list[dict]:
    """Return the to-dos due within days, by day, and then those that are long late."""
    soon = []
    late = []
    for item in sorted(items, key=todocommands.order):
        # Canvas says more about its own work.
        if item["source"] == "canvas" or item["due"] is None or item["due"] >= now + START_DAYS * DAY:
            continue
        if _is_long_late(item, now):
            late.insert(0, item)
        else:
            soon.append(item)
    return soon + late


def _is_long_late(item: dict, now: float) -> bool:
    return item["due"] < now - LATE_DAYS * DAY


def first_items(chosen: dict, now: float) -> list[dict]:
    """Return up to three things to do first, most pressing first.

    Each is {"text", "kind", "about"}: about is the event, assignment, job, pull request or
    project it came from, by which `do` acts on it.
    """

    def when(assignment: dict) -> float:
        return assignment["own_day"] or assignment["due_at"]

    things = []

    def add(to: list, text: str, kind: str, about: dict) -> None:
        to.append({"text": text, "kind": kind, "about": about})

    for event in chosen["events"]:
        if not event["all_day"] and now < event["start"] < now + 3600:
            minutes = max(1, round((event["start"] - now) / 60))
            add(things, f"Get ready for {first_line(event['title'], 60)}, in {minutes} min", "event", event)
    later = []
    old = []
    for assignment in sorted(chosen["due"], key=when):
        text = f"{first_line(assignment['name'], 60)} for {clean(assignment['course'])}"
        if assignment["off_list"]:
            continue
        if assignment["submitted_at"]:
            add(later, f"Check that {text} is handed in, as a mail says", "assignment", assignment)
        elif assignment["own_day"] is not None:
            to = things if assignment["own_day"] < now + DAY else later
            add(to, f"Do {text} (your day: {due_words(assignment['own_day'], now)})", "assignment", assignment)
        elif assignment["due_at"] < now:
            add(later, f"See if you can still hand in {text}", "assignment", assignment)
        elif assignment["due_at"] < now + DAY:
            add(things, f"Finish {text}, due within a day", "assignment", assignment)
        else:
            add(later, f"Start {text}", "assignment", assignment)
    for item in chosen["todos"]:
        if item.get("category") == todo.WAITING:
            continue  # Somebody else has to do it.
        words = due_words(item["due"], now)
        text = f"{first_line(item['title'], 70)} ({words}) · to-do {item['id']}"
        if _is_long_late(item, now):
            add(old, text, "todo", item)
        else:
            add(things if item["due"] < now + DAY else later, text, "todo", item)
    for job in chosen["jobs"]:
        verb = {"needs_approval": "Answer", "interrupted": "Go on with"}.get(job["state"], "Review")
        text = f"{verb} job {clean(job['id'])} in {clean(job['project_name'])}: {first_line(job['prompt'])}"
        add(things, text, "job", job)
    for pull in chosen["pulls"]:
        name = github.name_of(pull)
        to = old if pull["updated_at"] < now - PULL_DAYS * DAY else things
        if pull["checks"] in ("FAILURE", "ERROR"):
            add(to, f"Fix the failing checks of {name}", "pull", pull)
        elif pull["review"] == "CHANGES_REQUESTED":
            add(to, f"Answer the review of {name}", "pull", pull)
        elif pull["review"] == "APPROVED":
            add(to, f"Merge {name}, which is approved", "merge", pull)
    for pull in chosen["reviews"]:
        if not pull["draft"]:
            to = old if pull["updated_at"] < now - PULL_DAYS * DAY else things
            add(to, f"Review {github.name_of(pull)} for {clean(pull['author'])}", "review", pull)
    things += later + old
    # A project that was never worked in can still be kept active by hand.
    if not things and chosen["projects"] and chosen["projects"][0]["last_active"] > 0:
        project = chosen["projects"][0]
        add(things, f"Go on with {clean(project['name'])}, where you worked last", "project", {"name": project["name"]})
    return things[:MAX_FIRST]


def first_things(chosen: dict, now: float) -> list[str]:
    """Return the words of first_items."""
    texts = []
    for item in first_items(chosen, now):
        texts.append(item["text"])
    return texts


def render_today(chosen: dict, problems: dict, now: float, width: int | None = None) -> Group:
    """Lay out the day for a window of so many columns, or for this one."""
    day = time.localtime(now)
    parts = [Text(f"\n{time.strftime('%A', day)}, {day.tm_mday} {time.strftime('%B', day)}", style="bold")]
    things = first_things(chosen, now)
    if things:
        rows = []
        for number, thing in enumerate(things, 1):
            rows.append((f"{number}.", thing))
        add_section(parts, "DO FIRST", grid(rows))
        parts.append(Text("  Act on one: retep do 1", style="dim"))
    elif not chosen["goals"]:
        # Below, GOALS says what is needed.
        parts.append(Text("\nNothing presses, as far as Retep can see."))
    pulls = []
    for pull in chosen["pulls"]:
        name = github.name_of(pull)
        pulls.append((name, github.state_of(pull), f"{first_line(pull['title'], 70)} · {ago(pull['updated_at'], now)}"))
    projects = []
    for project in chosen["projects"]:
        projects.append((clean(project["name"]), last_activity(project["last_active"], now)))
    before = (("NEXT 24 HOURS", event_rows(chosen["events"], now, with_day=True), "calendar"),)
    after = (
        ("IMPORTANT MAIL", mail_rows(chosen["mail"], now), "mail"),
        (github.REVIEWS, github.review_rows(chosen["reviews"], now), "github"),
        (github.ISSUES, github.issue_rows(chosen["issues"], now), "github"),
        ("YOUR OPEN PULL REQUESTS", pulls, "github"),
        ("ACTIVE PROJECTS", projects, "status"),
    )
    _add_sections(parts, before)
    add_due(parts, chosen["due_this_week"])
    if chosen["goals"]:
        heading, lines = goalcommands.today_lines(chosen["goals"], now, width or Console().width)
        add_section(parts, "GOALS" + heading, Group(*lines))
    if chosen["goals_unread"]:
        parts.append(Text("\nYour goals could not be read. What is wrong: goals", style="dim"))
    add_waiting_jobs(parts, chosen["jobs"], {}, now)
    add_ended_jobs(parts, chosen["ended"], {}, now)
    _add_sections(parts, after)
    for name, problem in problems.items():
        parts.append(Text(f"\nProblem with {clean(name)}: {clean(problem)}", style="yellow"))
    return Group(*parts)


def _add_sections(parts: list, sections: tuple) -> None:
    """Add each (title, rows, command), and say which command shows what did not fit."""
    for title, rows, command in sections:
        if rows:
            add_section(parts, title, grid(rows[:MAX_ROWS]))
            if len(rows) > MAX_ROWS:
                parts.append(Text(f"  and {len(rows) - MAX_ROWS} more: retep {command}", style="dim"))


def run_today(args: list[str], as_json: bool) -> int:
    """today: show the day on one screen."""
    if args:
        raise commands.UsageError("today [--json]")
    commands.tell_waiting("Looking at your calendar, mail, courses and projects…")
    found, problems = read()
    now = time.time()
    chosen = pick(found, now)
    docommand.keep(first_items(chosen, now), now)
    if as_json:
        commands._print_json({**chosen, "first": first_things(chosen, now), "problems": problems})
    else:
        Console().print(render_today(chosen, problems, now))
    return 0
