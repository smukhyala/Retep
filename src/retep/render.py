"""Turns daemon answers into terminal output.

Collected text is untrusted. It is only ever placed in Text objects, which Rich
never reads as markup, after clean() has removed control characters.
"""

import shlex
import time
import unicodedata
from datetime import date
from email.utils import parseaddr

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

DAY = 86400
FUTURE_SECONDS = 300  # clocks may differ a little; further ahead, a time is wrong
# Facts this much older than expected are shown with their age.
STALE_SECONDS = 900
STATE_WORDS = {"succeeded": "done", "needs_approval": "needs you"}  # the others are said as they are
# What to call a job by how it or its team ended, where that says more than the state. With each, the
# state that it belongs to: a job keeps its ending when the person resumes, drops or refuses it.
ENDING_WORDS = {
    "stuck": ("failed", "stuck"),
    "limit": ("failed", "stopped at your limit"),
    "not_reviewed": ("failed", "not reviewed"),
    "plan_used_up": ("failed", "plan used up"),
    "question": ("needs_approval", "needs your answer"),
    "not_tested": ("succeeded", "done, not tested"),
}
# Invisible, but emoji and some scripts are written wrongly without them.
JOINERS = "\u200c\u200d"
# How much of a job's task or reason a one-line listing shows.
TASK_LENGTH = 60
REASON_LENGTH = 200
MAX_DUE = 6
DUE_DAYS = 7  # what is due later, or was due longer ago, is left to `todo` and `assignments`
# Said of work that Canvas only announces, such as for Gradescope.
ELSEWHERE = "hand in elsewhere"
MAX_EVENTS = 6
MAX_REVIEWS = 4
MAX_QUIET = 8  # names; the last worked on come first
MAX_MAIL = 3


def render_status(view: dict, now: float) -> RenderableType:
    """Lay out a GET /status answer."""
    names = view["project_names"]
    failed = set()
    for error in view["errors"]:
        failed.add((error["collector"], error["project_id"]))
    parts = [Text(header(view, now), style="bold")]
    add_jobs_and_processes(parts, view, failed, now)
    add_personal(parts, view, now)
    if view["active"]:
        rows = []
        for project in view["active"]:
            notes = stale_notes(project, view["refreshed_at"], failed, now)
            lines = project_lines(project, notes, now)
            rows.append((clean(project["name"]), "\n".join(lines)))
        add_section(parts, "ACTIVE PROJECTS", grid(rows))
    _add_names(parts, "QUIET", view["quiet"], MAX_QUIET)
    _add_names(parts, "MISSING", view["missing"])
    if view["missing"]:
        parts.append(Text("\n".join(_relink_lines(view))))
    if view["errors"]:
        lines = []
        for error in view["errors"]:
            owner = _project_name(error["project_id"], names)
            lines.append(f"  {owner}: {clean(error['collector'])}: {clean(error['message'])}")
        add_section(parts, "PROBLEMS", Text("\n".join(lines)))
    return Group(*parts)


def render_project_marks(view: dict, now: float) -> RenderableType:
    """List the active and the inactive projects, and which of them the person marked."""
    marks = view["marks"]
    rows = []
    for project in view["active"]:
        name = project["name"]
        about = last_activity(project["last_active"], now)
        rows.append((clean(name), about + (" · kept on" if name in marks else "")))
    parts = [Text("")]
    if rows:
        add_section(parts, f"ACTIVE ({len(rows)})", grid(rows))
    rows = []
    for name in view["quiet"]:
        about = last_activity(view.get("quiet_last_active", {}).get(name, 0), now)
        rows.append((clean(name), about + (" · kept off" if name in marks else "")))
    if rows:
        add_section(parts, f"INACTIVE ({len(rows)})", grid(rows))
    parts.append(Text("\nChange one: retep status project <name> on, off or auto", style="dim"))
    return Group(*parts)


def last_activity(at: float, now: float) -> str:
    """Say when a project was last worked on. 0 stands for not known."""
    return "last activity " + ago(at, now) if at > 0 else "no activity seen"


def render_explanation(result: dict, view: dict) -> RenderableType:
    """Lay out a POST /explain answer without an error, as a separate Inferred section."""
    parts = [Text(""), Text("Inferred", style="bold")]
    if not result["statements"]:
        parts.append(Text("  Nothing to add."))
    labels = _fact_labels(view)
    for statement in result["statements"]:
        cited = []
        for fact_id in statement["fact_ids"]:
            label = labels.get(fact_id)
            if label is None:
                label = _label_from_id(fact_id, view["project_names"])
            if label not in cited:
                cited.append(label)
        parts.append(Text("  " + clean(statement["text"])))
        parts.append(Text("    based on: " + ", ".join(cited), style="dim"))
    return Group(*parts)


def clean(value: object) -> str:
    """Return a value as one line of text, without control or formatting characters."""
    kept = []
    for character in str(value):
        category = unicodedata.category(character)
        if character in "\t\r\n" or category in ("Zl", "Zp"):
            kept.append(" ")
        elif character in JOINERS or not category.startswith("C"):
            kept.append(character)
    return "".join(kept)


def first_line(value: str, length: int = TASK_LENGTH) -> str:
    """Return the first line of a text that has one, cleaned and cut to length."""
    text = clean(str(value).strip().split("\n")[0]).strip()
    if len(text) > length:
        text = text[: length - 1] + "…"
    return text


def state_name(state: str) -> str:
    """Spell a job state or report outcome for reading. Every screen uses these words."""
    return STATE_WORDS.get(state) or clean(state).replace("_", " ")


def job_state(job: dict, now: float) -> str:
    """Return what to call the state of a job as the daemon sends it, such as "running"."""
    if job.get("waits_until"):
        return "waits until " + when(job["waits_until"], now)
    if job.get("used_up"):
        return "plan used up"
    ending = telling_ending(job["state"], job.get("ending"))
    if ending is not None:
        return ENDING_WORDS[ending][1]
    return state_name(job["state"])


def said_state(job: dict, now: float) -> str:
    """Return job_state so that it can follow the job in a sentence, such as "is running"."""
    state = job_state(job, now)
    return state if job.get("waits_until") else f"is {state}"


def done_by(job: dict) -> str:
    """Say of a job as the daemon sends it what models.Job.done_by says."""
    return "team" if job.get("is_team") else clean(job["agent"])


def telling_ending(state: str, ending: str | None) -> str | None:
    """Return how a job ended if that says more than the job's state and still holds, or None."""
    if ending in ENDING_WORDS and ENDING_WORDS[ending][0] == state:
        return ending
    return None


def when(at: float, now: float) -> str:
    """Return a time to come as briefly as it stays clear."""
    then = time.localtime(at)
    clock = time.strftime("%H:%M", then)
    if time.localtime(now)[:3] == then[:3]:
        return clock
    if at - now < 6 * DAY:
        return time.strftime("%a ", then) + clock
    return f"{then.tm_mday} {time.strftime('%b', then)} {clock}"


def add_jobs_and_processes(parts: list, view: dict, failed: set, now: float) -> None:
    """Add NEEDS YOU and READY TO REVIEW, then RUNNING with its jobs ahead of other processes."""
    names = view["project_names"]
    running = []
    for job in view.get("jobs", []):
        if job["state"] in ("running", "queued"):
            attempt = view.get("job_attempts", {}).get(job["id"])
            name = clean(names.get(job["project_id"], job["project_name"]))
            running.append(("job " + clean(job["id"]), name, _job_progress(job, attempt, now)))
    add_waiting_jobs(parts, [*view.get("jobs", []), *view.get("to_review", [])], names, now)
    add_ended_jobs(parts, view.get("ended", []), names, now)
    has_jobs = bool(running)
    for fact, count in _running_groups(view["running"]):
        stale = now - fact["observed_at"] > STALE_SECONDS
        stale = stale or (fact["collector"], None) in failed
        row = _running_row(fact, count, names, stale, now)
        if has_jobs:
            row = ("", *row)
        running.append(row)
    if running:
        add_section(parts, "RUNNING", grid(running))


def add_waiting_jobs(parts: list, jobs: list[dict], names: dict, now: float) -> None:
    """Add the jobs that cannot go on without the person, and those whose changes wait for a look."""
    needs_you = []
    to_review = []
    for job in jobs:
        name = clean(names.get(job.get("project_id"), job["project_name"]))
        label = "job " + clean(job["id"])
        if job["state"] == "needs_approval":
            needs_you.append((label, name, _request(job)))
        elif job["state"] == "interrupted":
            needs_you.append((label, name, "interrupted · " + first_line(job["prompt"])))
        elif job["state"] == "succeeded":
            text = f"{first_line(job['prompt'])} · {age(job['finished_at'], now)}"
            if telling_ending(job["state"], job.get("ending")) == "not_tested":
                text += " · not tested"
            to_review.append((label, name, text))
    if needs_you:
        add_section(parts, "NEEDS YOU", grid(needs_you))
        parts.append(Text("  What to do: retep jobs <id>", style="dim"))
    if to_review:
        add_section(parts, "READY TO REVIEW", grid(to_review[:MAX_REVIEWS]))
        if len(to_review) > MAX_REVIEWS:
            parts.append(Text(f"  and {len(to_review) - MAX_REVIEWS} more: retep review", style="dim"))
        else:
            parts.append(Text("  Look at one: retep review <id>", style="dim"))


def add_ended_jobs(parts: list, jobs: list[dict], names: dict, now: float) -> None:
    """Add the jobs that lately failed, or have an answer to read."""
    rows = []
    for job in jobs[:MAX_REVIEWS]:
        name = clean(names.get(job.get("project_id"), job["project_name"]))
        text = f"{job_state(job, now)} · {first_line(job['prompt'])} · {age(job['finished_at'], now)}"
        rows.append(("job " + clean(job["id"]), name, text))
    if rows:
        add_section(parts, "ENDED IN THE LAST DAY", grid(rows))
        more = f"and {len(jobs) - len(rows)} more: retep jobs · " if len(jobs) > len(rows) else ""
        parts.append(Text(f"  {more}Read one: retep jobs <id>", style="dim"))


def add_personal(parts: list, view: dict, now: float) -> None:
    """Add the day ahead, what is due, and mail."""
    ahead = next_day(view.get("events", []), now)
    if ahead:
        rows = event_rows(ahead[:MAX_EVENTS], now, with_day=True)
        add_section(parts, "NEXT 24 HOURS", grid(rows))
        if len(ahead) > MAX_EVENTS:
            parts.append(Text(f"  and {len(ahead) - MAX_EVENTS} more: retep calendar", style="dim"))
    add_due(parts, due_items(view.get("todos", []), view.get("assignments", []), now))
    mail = primary(view.get("mail", []))
    if mail:
        important = []
        for message in mail:
            if message["important"]:
                important.append(message)
        title = f"UNREAD MAIL ({len(mail)}, {len(important)} important)"
        add_section(parts, title, grid(mail_rows(important or mail, now)[:MAX_MAIL]))
        if len(mail) > MAX_MAIL:
            parts.append(Text("  All of it: retep mail", style="dim"))


def next_day(events: list[dict], now: float, seconds: float = DAY) -> list[dict]:
    """Return what is on now or starts within 24 hours, or seconds, in order, each event once."""

    def begin(event: dict) -> float:
        return event["start"]

    ahead = []
    seen = set()
    for event in sorted(events, key=begin):
        # Somebody invited at two addresses has it in both accounts.
        same = (event["title"], event["start"], event["end"])
        if event["end"] > now and event["start"] < now + seconds and same not in seen:
            seen.add(same)
            ahead.append(event)
    return ahead


def primary(mails: list[dict]) -> list[dict]:
    """Return the mail that is not in another tab and not a newsletter."""
    kept = []
    for mail in mails:
        # Facts stored by an earlier version have no group, and were filtered then.
        if mail.get("group", "primary") == "primary":
            kept.append(mail)
    return kept


def event_rows(events: list[dict], now: float, with_day: bool) -> list[tuple[str, ...]]:
    """Return when each event is, and what and where. Without with_day, its ref comes first."""
    rows = []
    today = time.localtime(now).tm_yday
    for event in events:
        start = time.localtime(event["start"])
        if event["all_day"]:
            when = "all day"
        elif event["start"] <= now:
            when = f"now, until {_end(event, now)}"
        else:
            when = f"{time.strftime('%H:%M', start)}–{_end(event, event['start'])}"
        if with_day and event["start"] > now and start.tm_yday != today:
            when = f"{time.strftime('%a', start)} {when}"
        details = first_line(event["title"], 80)
        if event["place"].strip():
            details += " · " + first_line(event["place"])
        rows.append((when, details) if with_day else (clean(event.get("ref", "")), when, details))
    return rows


def _end(event: dict, since: float) -> str:
    """Return when an event ends, with the day if that is a day or more after since."""
    end = time.localtime(event["end"])
    clock = time.strftime("%H:%M", end)
    if event["end"] - since < DAY:
        return clock
    if event["end"] - since < 6 * DAY:
        return f"{time.strftime('%a', end)} {clock}"
    return f"{_date(event['end'], since)} {clock}"


def _sender(written: str) -> str:
    """Return who wrote, from a From header. Not every one keeps to the rules."""
    name, address = parseaddr(written)
    return clean(name or address or written.partition("<")[0].strip(' "') or written or "unknown")


def mail_rows(
    mails: list[dict], now: float, with_account: bool = False
) -> list[tuple[str, ...]]:
    """Return the ref, who wrote, and the subject and age of each message, newest first.

    With with_account, the inbox comes after the ref.
    """

    def when(mail: dict) -> float:
        return mail["at"]

    rows = []
    for mail in sorted(mails, key=when, reverse=True):
        row = [clean(mail.get("ref", ""))]
        if with_account:
            row.append(clean(mail["account"]))
        row.append(_sender(mail["from"])[:30])
        row.append(f"{first_line(mail['subject'], 80)} · {age(mail['at'], now)}")
        rows.append(tuple(row))
    return rows


def due_words(due: float | None, now: float) -> str:
    """Say when something is due, by days on the person's calendar."""
    if due is None:
        return ""
    day = date.fromtimestamp(due)
    days = (day - date.fromtimestamp(now)).days
    if days < 0:
        return _count(-days, "day") + " late"
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    if days < 7:
        return day.strftime("%A")
    return f"{day.day} {day.strftime('%b')}" + ("" if day.year == date.fromtimestamp(now).year else f" {day.year}")


def due_when(item: dict, now: float) -> str:
    """Say when a to-do is due. Canvas also gives the time of day, unless the person chose the day."""
    words = due_words(item["due"], now)
    if item["source"] != "canvas" or item["due"] is None or words.endswith("late"):
        return words
    if item["due"] != item.get("found_due"):
        return words
    return words + time.strftime(" %H:%M", time.localtime(item["due"]))


def due_items(todos: list[dict], assignments: list[dict], now: float) -> list[dict]:
    """Return what is due within a week or late: to-dos and Canvas work in one list, each once.

    Each is {"id", "title", "due", "when", "notes": [str]}. id is the to-do's number, or None for
    Canvas work that is not on the to-do list. What is over a week late comes last.
    """
    pages = {}
    for assignment in assignments:
        if assignment.get("url"):
            pages[assignment["url"]] = assignment
    soon = []
    late = []
    listed = set()
    for item in todos:
        work = pages.get(item.get("source_key")) if item["source"] == "canvas" else None
        if work is not None:
            listed.add(work["url"])
        if item["due"] is None or item["due"] >= now + DUE_DAYS * DAY:
            continue
        is_long_late = item["due"] < now - DUE_DAYS * DAY
        if item["source"] == "canvas" and (is_long_late or (work is not None and _may_be_done(work, now))):
            continue  # Canvas often cannot tell that something was done.
        found = {
            "id": item["id"], "title": item["title"], "due": item["due"], "when": due_when(item, now),
            "notes": _work_notes(work, now) if work is not None else [],
        }
        if is_long_late:
            late.insert(0, found)
        else:
            soon.append(found)
    for assignment in assignments:
        due = assignment["due_at"]
        if assignment.get("url") in listed or due is None or abs(due - now) > DUE_DAYS * DAY:
            continue
        if _may_be_done(assignment, now):
            continue
        title = f"{assignment['name']} ({assignment['course']})"
        when = due_when({"source": "canvas", "due": due, "found_due": due}, now)
        soon.append({"id": None, "title": title, "due": due, "when": when, "notes": _work_notes(assignment, now)})

    def by_day(item: dict) -> tuple:
        return item["due"], item["id"] or 0

    soon.sort(key=by_day)
    late.sort(key=by_day, reverse=True)
    return soon + late


def _may_be_done(assignment: dict, now: float) -> bool:
    return assignment["due_at"] is not None and assignment["due_at"] < now and assignment["elsewhere"] and not assignment["missing"]


def _work_notes(assignment: dict, now: float) -> list[str]:
    """Return what Canvas does not say by itself about one assignment."""
    notes = []
    if assignment.get("submitted_at"):
        notes.append(f"mail says submitted {age(assignment['submitted_at'], now)}, check that it is this course")
    elif assignment["elsewhere"]:
        notes.append(ELSEWHERE)
    if assignment.get("off_list"):
        notes.append("off your to-do list")
    return notes


def add_due(parts: list, items: list[dict]) -> None:
    """Add what due_items found, with the numbers that `todo` knows."""
    if not items:
        return
    rows = []
    for item in items[:MAX_DUE]:
        number = "" if item["id"] is None else str(item["id"])
        rows.append((number, item["when"], " · ".join([first_line(item["title"], 80), *item["notes"]])))
    add_section(parts, "DUE THIS WEEK", grid(rows))
    if len(items) > MAX_DUE:
        parts.append(Text(f"  and {len(items) - MAX_DUE} more: retep todo", style="dim"))


def due_rows(
    assignments: list[dict], now: float, newest_first: bool = False
) -> list[tuple[str, str, str]]:
    """Return course, when it is due, and name for each, in order of the due date.

    submitted_at, if an assignment has it, is a hint and takes nothing away.
    """

    def when(assignment: dict) -> float:
        return assignment["due_at"] or 0.0

    rows = []
    for assignment in sorted(assignments, key=when, reverse=newest_first):
        name = first_line(assignment["name"], 80)
        notes = _work_notes(assignment, now)
        if notes:
            name += " · " + " · ".join(notes)
        rows.append((clean(assignment["course"]), _due(assignment["due_at"], now), name))
    return rows


def _due(at: float | None, now: float) -> str:
    if at is None:
        return "no date"
    if at < now:
        return "was due " + _date(at, now)
    then = time.localtime(at)
    if at - now > 6 * DAY:
        day = _date(at, now)
    elif then.tm_yday == time.localtime(now).tm_yday:
        day = "today"
    else:
        day = time.strftime("%a", then)
    return f"due {day} {time.strftime('%H:%M', then)}"


def _request(job: dict) -> str:
    """Say what a job that needs approval is asking for."""
    report = job["report"]
    if report is None:
        return "needs your approval"
    reason = first_line(report["reason"] or report["summary"], REASON_LENGTH)
    profile = report["requested_profile"]
    if profile is None:
        return "needs you: " + reason
    if profile == "edit+network":
        return "wants network access: " + reason
    return f"wants the {clean(profile)} profile: {reason}"


def _job_progress(job: dict, attempt: dict | None, now: float) -> str:
    """Describe a running or queued job: its agent, how long or that it waits, its task."""
    agent = done_by(job)
    parts = []
    if attempt is not None and job["state"] == "running":
        agent = attempt["agent"]
        parts.append(_duration(attempt["started_at"], now))
    else:
        parts.append(job_state(job, now))
    return " · ".join([clean(agent), *parts, first_line(job["prompt"])])


def _relink_lines(view: dict) -> list[str]:
    """Offer to reconnect projects that may have moved."""
    lines = []
    for name in view["missing"]:
        path = view["moved"].get(name)
        if path is not None:
            command = f"retep projects relink {shlex.quote(clean(name))} {shlex.quote(clean(path))}"
            lines.append(f"  {clean(name)} may now be {clean(path)}. If so, run:")
            lines.append("    " + command)
    if not lines:
        lines.append("  If one moved: retep projects relink <name> <new path>")
    return lines


def stale_notes(
    project: dict, refreshed_at: float | None, failed: set, now: float
) -> dict[str, str]:
    """Return, by collector, a note giving the age of facts the last refresh did not renew."""
    notes = {}
    for fact in project["facts"]:
        collector = fact["collector"]
        stale = (collector, fact["project_id"]) in failed or (collector, None) in failed
        if refreshed_at is not None and refreshed_at - fact["observed_at"] > STALE_SECONDS:
            stale = True
        if stale:
            notes[collector] = f" (as of {age(fact['observed_at'], now)})"
    return notes


def header(view: dict, now: float) -> str:
    refreshed_at = view["refreshed_at"]
    if refreshed_at is None:
        state = "no facts yet, the first refresh has not finished"
    else:
        state = "facts from " + age(refreshed_at, now)
    if view["refreshing"]:
        state = state + " · refreshing"
    local = time.localtime(now)
    clock = time.strftime("%b %H:%M", local)
    return f"Retep · {local.tm_mday} {clock} · {state}"


def age(at: float, now: float) -> str:
    """Say how long ago a time was; after two weeks, or for a future time, give the date."""
    seconds = now - at
    if seconds < -FUTURE_SECONDS:
        return _date(at, now)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < DAY:
        return _count(int(seconds // 3600), "hour") + " ago"
    if seconds < 14 * DAY:
        return _count(int(seconds // DAY), "day") + " ago"
    return _date(at, now)


def _date(at: float, now: float) -> str:
    then = time.localtime(at)
    date = f"{then.tm_mday} {time.strftime('%b', then)}"
    if then.tm_year != time.localtime(now).tm_year:
        date = f"{date} {then.tm_year}"
    return date


def ago(at: float, now: float) -> str:
    """Say how long ago a time was, in months and years when it is long."""
    days = int((now - at) // DAY)
    if days < 14:
        return age(at, now)
    if days < 60:
        return _count(days // 7, "week") + " ago"
    if days < 730:
        return _count(days // 30, "month") + " ago"
    return _count(days // 365, "year") + " ago"


def _count(number: int, word: str) -> str:
    if number == 1:
        return f"1 {word}"
    return f"{number} {word}s"


def _duration(since: float, now: float) -> str:
    seconds = max(0, now - since)
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    if seconds < DAY:
        return _count(int(seconds // 3600), "hour")
    return _count(int(seconds // DAY), "day")


def add_section(parts: list, title: str, body: RenderableType) -> None:
    parts.append(Text(""))
    parts.append(Text(title, style="bold"))
    parts.append(body)


def _add_names(parts: list, title: str, names: list[str], limit: int | None = None) -> None:
    """Add a one-line list of projects, if there are any, with at most limit names."""
    if not names:
        return
    cleaned = []
    for name in names[:limit]:
        cleaned.append(clean(name))
    parts.append(Text(""))
    line = Text()
    line.append(f"{title} ({len(names)})", style="bold")
    line.append("  " + ", ".join(cleaned))
    if len(cleaned) < len(names):
        line.append(f" and {len(names) - len(cleaned)} more: retep status projects", style="dim")
    parts.append(line)


def grid(rows: list[tuple[str, ...]]) -> Table:
    """Indented columns: one or more names, then the details. Rows have equal length."""
    grid = Table.grid(padding=(0, 2))
    grid.add_column()
    for _ in rows[0]:
        grid.add_column(overflow="fold")
    for row in rows:
        cells = [Text("")]
        for name in row[:-1]:
            cells.append(Text(name, style="cyan"))
        cells.append(Text(row[-1]))
        grid.add_row(*cells)
    return grid


def _project_name(project_id: str | None, names: dict) -> str:
    if project_id is None:
        return "machine"
    return clean(names.get(project_id, project_id))


def _running_label(fact: dict) -> str:
    return clean(fact["value"].get("agent") or fact["value"]["name"])


def _running_groups(facts: list[dict]) -> list[tuple[dict, int]]:
    """Return, for each project and process name, the oldest process and how many there are."""
    groups = {}
    for fact in facts:
        key = (fact["project_id"], _running_label(fact))
        oldest, count = groups.get(key, (fact, 0))
        if fact["value"]["started_at"] < oldest["value"]["started_at"]:
            oldest = fact
        groups[key] = (oldest, count + 1)
    return list(groups.values())


def _running_row(
    fact: dict, count: int, names: dict, stale: bool, now: float
) -> tuple[str, str]:
    value = fact["value"]
    label = _running_label(fact)
    if count > 1:
        label = f"{label} ×{count}"
    # It is only known to have run until it was last seen.
    details = f"{label} · {_duration(value['started_at'], fact['observed_at'])}"
    if stale:
        details = f"{details} (as of {age(fact['observed_at'], now)})"
    return _project_name(fact["project_id"], names), details


def project_lines(project: dict, notes: dict[str, str], now: float) -> list[str]:
    """Describe one active project: a summary line, then one line per other finding."""
    head = None
    commit = None
    latest = None
    task = None
    changed = None
    output = None
    limit = None
    changed_worktrees = 0
    unknown_worktrees = 0
    sessions = {}
    for fact in project["facts"]:
        kind = fact["kind"]
        value = fact["value"]
        if kind == "git.head":
            head = value
        elif kind == "git.commit":
            commit = _newer(commit, value)
        elif kind == "git.latest":
            latest = value
        elif kind == "git.worktree":
            if value["dirty"] is None:
                unknown_worktrees += 1
            elif value["dirty"] > 0:
                changed_worktrees += 1
        elif kind == "docs.task" and task is None:
            task = value
        elif kind == "files.recent":
            changed = _newer(changed, value)
        elif kind == "files.output":
            output = _newer(output, value)
        elif kind == "files.truncated":
            limit = value["limit"]
        elif kind == "session.recent":
            sessions[value["agent"]] = _newer(sessions.get(value["agent"]), value)

    # The main folder's own branch goes without saying; a newer commit elsewhere names its place.
    place = ""
    if latest is not None and (commit is None or latest["at"] > commit["at"]):
        commit = latest
        place = f" on {latest['branch'] or 'no branch'}"

    summary = []
    if head is not None:
        summary.extend(_head_parts(head))
    if commit is not None:
        summary.append("last commit " + age(commit["at"], now) + place)
    # The main folder is not counted as a worktree, and "clean" speaks only for it.
    if head is not None and head["worktrees"] > 0:
        worktrees = f"{_count(head['worktrees'], 'worktree')}, {head['active_worktrees']} active"
        if changed_worktrees:
            worktrees = f"{worktrees}, {changed_worktrees} with changes"
        if unknown_worktrees:
            worktrees = f"{worktrees}, {unknown_worktrees} could not be checked"
        summary.append(worktrees)
    if not summary:
        summary.append(last_activity(project["last_active"], now))

    docs_note = notes.get("docs", "")
    files_note = notes.get("files", "")
    sessions_note = notes.get("sessions", "")
    lines = [clean(" · ".join(summary)) + notes.get("git", "")]
    if commit is not None:
        lines.append(f'latest commit: "{clean(commit["subject"])}"')
    if task is not None:
        lines.append(f'next in {clean(task["file"])}: "{clean(task["text"])}"{docs_note}')
    for agent in sorted(sessions):
        lines.append(f"{clean(agent)} session {age(sessions[agent]['at'], now)}{sessions_note}")
    if changed is not None:
        lines.append(f"latest change: {clean(changed['path'])}, {age(changed['at'], now)}{files_note}")
    if output is not None:
        lines.append(f"latest output: {clean(output['path'])}, {age(output['at'], now)}{files_note}")
    if limit is not None:
        lines.append(f"file scan stopped at {clean(limit)} entries, so file facts may be incomplete")
    return lines


def _head_parts(head: dict) -> list[str]:
    parts = [head["branch"]]
    if head["dirty"] == 0:
        parts.append("clean")
    else:
        parts.append(f"{head['dirty']} uncommitted")
    if head["unpushed"]:
        parts.append(f"{head['unpushed']} unpushed")
    return parts


def _newer(current: dict | None, candidate: dict) -> dict:
    if current is None or candidate["at"] > current["at"]:
        return candidate
    return current


def _fact_labels(view: dict) -> dict[str, str]:
    """Name each fact in the view by its project and kind, for citations."""
    facts = list(view["running"])
    for project in view["active"]:
        facts.extend(project["facts"])
    labels = {}
    for fact in facts:
        owner = _project_name(fact["project_id"], view["project_names"])
        labels[fact["id"]] = f"{owner} {clean(fact['kind'])}"
    return labels


def _label_from_id(fact_id: str, names: dict) -> str:
    """Name a fact that is not in the view, from its "<kind>:<project id>:<n>" ID."""
    kind, _, rest = fact_id.partition(":")
    owner = rest.rpartition(":")[0]
    if owner in names:
        return f"{clean(names[owner])} {clean(kind)}"
    return clean(fact_id)
