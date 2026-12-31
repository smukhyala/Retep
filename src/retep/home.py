"""The overview that the interface opens with: what to do first, and the rest of the to-do list.

It is read from the database and not asked of the daemon, so it shows at once, also while the
daemon is busy, or not there. How old the facts are stands at the top.
"""

from contextlib import closing
from dataclasses import asdict

from rich.console import Group, RenderableType
from rich.text import Text

from retep import config, launcher, later, nightshift, paths, status, today, todocommands, triage, waiting
from retep.jobstore import JobStore, paths_to_text
from retep.render import add_section, age, clean, due_when, event_rows, first_line, grid, header, primary
from retep.store import Store
from retep.todostore import TodoStore

ACCENT = "#6b9e5b"  # cactus green
TROUBLE = "#c0605a"
NEEDS = "#d0963c"  # what waits for the person
MAX_LISTED = 8  # to-dos, in a window that is high enough
MIN_LISTED = 3


def read(now: float) -> dict:
    """Return what is stored, without changing anything.

    {"view", "jobs"} are what GET /status and /jobs have, "first" is what today.first_items
    returns, "listed" what also_to_do returns, "open" the number of open to-dos, "to_sort" how many need a decision, "chosen" what
    today.pick returns, and "found" what it was given. Raises launcher.NotSetUp, config.ConfigError, or RuntimeError if there is no
    database that this version can read.
    """
    settings = config.load()
    if settings is None:
        raise launcher.NotSetUp("Retep is not set up yet. Run: retep init")
    path = paths.location() / "retep.db"
    course_mail = []
    accounts = []
    jobs = []
    with (
        closing(Store(path, read_only=True)) as store,
        closing(JobStore(path, read_only=True)) as job_store,
        closing(TodoStore(path, read_only=True)) as todo_store,
    ):
        view = status.to_dict(status.build_status(store, settings, now, False, job_store))
        for fact in store.facts():
            if fact.kind == "google.course_mail":
                course_mail.append(fact.value)
            elif fact.kind == "google.account":
                accounts.append(fact.value)
        for job in job_store.jobs():
            jobs.append(waiting.add_to(paths_to_text(asdict(job))))
        todos = todo_store.items()
        off_list = todo_store.off_list()
        every_todo = [*todo_store.items(None), *todo_store.items("deleted")]
        to_sort = triage.queue(every_todo, todo_store.kept(), view["assignments"], now)
    # Pull requests are not stored, so only `today` knows them.
    found = {
        "jobs": view["jobs"], "projects": view, "todos": todos, "off_list": off_list,
        "google": {"events": view["events"], "mail": view["mail"], "course_mail": course_mail, "accounts": accounts},
        "canvas": {"assignments": view["assignments"]},
    }
    chosen = today.pick(found, now)
    first = today.first_items(chosen, now)
    return {
        "view": view, "jobs": jobs, "chosen": chosen, "first": first,
        "listed": also_to_do(todos, chosen["due_this_week"], first, now), "open": len(todos),
        "to_sort": len(to_sort), "night": nightshift.line(now), "found": found, "later": later.shown(),
    }


def also_to_do(todos: list[dict], due: list[dict], first: list[dict], now: float) -> list[tuple[str, str, str]]:
    """Return number, day and title of the to-dos that are not among the first things.

    What is due this week comes first, in the order of due_items, then new ones, later ones, and
    those without a day.
    """
    shown = set()
    pages = set()
    for thing in first:
        if thing["kind"] == "todo":
            shown.add(thing["about"]["id"])
        elif thing["kind"] == "assignment":
            pages.add(thing["about"].get("url"))
    known = {}
    for item in todos:
        if item["source"] == "canvas" and item["source_key"] in pages:
            shown.add(item["id"])
        known[item["id"]] = item
    rows = []
    for item in due:
        # Canvas work without a number is off the list, or not on it yet.
        if item["id"] is not None and item["id"] not in shown:
            shown.add(item["id"])
            rows.append((str(item["id"]), item["when"], " · ".join([first_line(item["title"], 80), *item["notes"]])))

    def new_first(item: dict) -> tuple:
        return not item["is_new"], *todocommands.order(item)

    for item in sorted(known.values(), key=new_first):
        # due_items left out what is late in Canvas, on purpose.
        is_late = item["due"] is not None and item["due"] < now
        if item["id"] not in shown and not is_late:
            title = first_line(item["title"], 80) + ("  · new" if item["is_new"] else "")
            rows.append((str(item["id"]), due_when(item, now), title))
    return rows


def render_home(stored: dict, now: float, limit: int = MAX_LISTED) -> RenderableType:
    """Lay out what read returned, with at most limit to-dos below the first things."""
    title = Text(header(stored["view"], now), style="dim")
    title.stylize(f"not dim bold {ACCENT}", 0, len("Retep"))
    parts = [title]
    if stored.get("last"):
        at, rows = stored["last"]
        add_section(parts, f"LAST TIME · {age(at, now)}", grid(rows))
        parts.append(Text("  Go on with the first: /last", style="dim"))
    rows = []
    for number, thing in enumerate(stored["first"], 1):
        rows.append((f"{number}.", thing["text"]))
    if rows:
        add_section(parts, "DO FIRST", grid(rows))
    else:
        parts.append(Text("\nNothing presses, as far as Retep can see."))
    listed = stored["listed"][:limit]
    if listed:
        add_section(parts, "ALSO TO DO" if rows else "TO DO", grid(listed))
        more = len(stored["listed"]) - len(listed)
        note = f"and {more} more: /todo all · done" if more else "Done"
        parts.append(Text(f"  {note} with one: /todo complete <its to-do number>", style="dim"))
    elif stored["open"] == 0:
        parts.append(Text("\nYour to-do list is empty. Add something: /work <what you need to do>", style="dim"))
    if stored["to_sort"]:
        need = "1 needs" if stored["to_sort"] == 1 else f"{stored['to_sort']} need"
        parts.append(Text(f"  {need} a quick decision: /triage", style="dim"))
    later.add_near(parts, stored.get("later", []), now)
    parts.append(Text(""))
    if stored.get("night"):
        parts.append(Text(stored["night"]))
    parts += _other_lines(stored, now)
    tips = "/today checks your accounts too · /guide · /help"
    parts.append(Text(("/do 1 begins the first · " if rows else "") + tips, style="dim"))
    return Group(*parts)


def _other_lines(stored: dict, now: float) -> list[Text]:
    """Return the next event, and a count of what `status` shows in full."""
    lines = []
    told = []
    for thing in stored["first"]:
        told.append(thing["about"])
    for event in stored["chosen"]["events"]:
        if not event["all_day"] and event not in told and not lines:
            when, what = event_rows([event], now, with_day=True)[0]
            lines.append(Text(f"Next: {when}  {what}"))
    view = stored["view"]
    needs_you = 0
    running = 0
    queued = 0
    for job in view["jobs"]:
        needs_you += job["state"] in ("needs_approval", "interrupted")
        running += job["state"] == "running"
        queued += job["state"] == "queued"
    counts = []
    for number, words in (
        (needs_you, "job needs you|jobs need you"),
        (running, "job at work|jobs at work"),
        (queued, "job waits to start|jobs wait to start"),
        (len(view["to_review"]), "job to review|jobs to review"),
        (len(view["ended"]), "other job ended|other jobs ended"),
        (len(primary(view["mail"])), "unread mail|unread mails"),
        (len(view["active"]), "active project|active projects"),
        (len(view["errors"]), "problem|problems"),
    ):
        if number:
            one, many = words.split("|")
            counts.append(f"{number} {one if number == 1 else many}")
    if counts:
        lines.append(Text(clean(" · ".join(counts)) + ": /status", style="dim"))
    return lines
