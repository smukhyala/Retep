"""The commands work, todo and harvest."""

import difflib
import shlex
import subprocess
import sys
import time
from datetime import date

from rich.console import Console, Group
from rich.text import Text

from retep import client, jobcommands, todo
from retep.render import DAY, DUE_DAYS, add_section, ago, clean, due_when, due_words, first_line, grid, job_state, last_activity

WORK_USAGE = "work <what you need to do, in your own words> [--json]"
TODO_USAGE = (
    "todo [all | <number> | add <text> | done | week | read | complete <item> | delete <item> | reopen <number>"
    " | assign date <item> <date> | move <item> <category> | run <item>"
    " | auto [mail | granola | jobs] [on | off] | block <sender> | unblock <sender>] [--json]"
)
HARVEST_USAGE = "harvest [mail <id> | note <id>] [--json]"
VERBS = [
    "all", "add", "done", "week", "read", "complete", "delete", "reopen", "assign", "move", "run", "auto",
    "block", "unblock",
]
MAX_LENGTH = 60_000  # characters of a text that the daemon takes
READ_TIMEOUT = 600
MAX_SHORT = 15
MAX_DONE = 40
MAX_WORKED_ON = 8
FROM = {"mail": "mail", "granola": "Granola", "canvas": "Canvas", "paste": "pasted text"}
AUTO = {
    "mail": "The text of Primary mail goes to Codex (OpenAI) to find to-dos",
    "granola": "The text of new Granola notes goes to Codex (OpenAI) to find to-dos",
    "jobs": "Read-only agent jobs start by themselves for to-dos you typed, up to 3 a day",
}


def day_words(due: float, now: float) -> str:
    """Say when something is due, always with the date, so that a wrong day is noticed."""
    words = due_words(due, now)
    day = date.fromtimestamp(due)
    short = f"{day.day} {day.strftime('%b')}"
    return words if words.startswith(short) else f"{words}, {short}"


def order(item: dict) -> tuple:
    """Sort by day, those without one last."""
    return (item["due"] is None, item["due"] or 0, item["id"])


def rows_of(items: list[dict], now: float) -> list[tuple[str, ...]]:
    """Return number, day and title of each item, with where it came from."""
    rows = []
    for item in sorted(items, key=order):
        text = first_line(item["title"], todo.MAX_TITLE)
        notes = []
        # A course in the title says it of Canvas work.
        if item["source"] in FROM and item["source"] != "canvas":
            notes.append("from " + FROM[item["source"]])
        if item["job_id"] and item["job_id"] != "refused":
            notes.append(f"job {clean(item['job_id'])}")
        if item["is_new"]:
            notes.insert(0, "new")
        if notes:
            text += "  · " + " · ".join(notes)
        rows.append((str(item["id"]), due_when(item, now), text))
    return rows


def lists_in(answer: dict) -> list[str]:
    """Return every list, as the daemon's to-dos tell. One from before names only those in use."""
    if "lists" in answer:
        return answer["lists"]
    used = []
    for item in answer["items"]:
        used.append(item["category"])
    return todo.categories(todo.own_lists(used))


def render_todos(items: list[dict], now: float, everything: bool, lists: list[str]) -> Group:
    """Lay out open to-dos: the most pressing ones, or all by category, in the order of lists."""
    parts = []
    if not items:
        return Group(Text("Nothing to do. Add something: retep work <what you need to do>"))
    if not everything:
        pressing = []
        later = []
        rest = 0
        for item in sorted(items, key=order):
            soon = item["due"] is not None and item["due"] < now + DUE_DAYS * DAY
            if item["source"] == "canvas" and soon and item["due"] < now - DUE_DAYS * DAY:
                rest += 1
            elif soon or item["is_new"]:
                pressing.append(item)
            else:
                later.append(item)
        # A short list shows whole. Of a long one, only what presses.
        if len(pressing) + len(later) > MAX_SHORT:
            rest += len(later) + len(pressing[MAX_SHORT:])
            pressing = pressing[:MAX_SHORT]
            later = []
        if pressing:
            add_section(parts, "TO DO, THIS WEEK AND NEW", grid(rows_of(pressing, now)))
        else:
            parts.append(Text("Nothing is due this week."))
        if later:
            add_section(parts, "LATER, OR WITHOUT A DATE", grid(rows_of(later, now)))
        if rest:
            parts.append(Text(f"\n{rest} more: retep todo all", style="dim"))
    else:
        shown = list(lists)
        for item in items:
            # The person removed this list, but not what is in it.
            if item["category"] not in shown:
                shown.append(item["category"])
        for category in shown:
            some = []
            for item in items:
                if item["category"] == category:
                    some.append(item)
            if some:
                add_section(parts, f"{clean(category).upper()} ({len(some)})", grid(rows_of(some, now)))
    parts.append(Text("\nDone with one: retep todo complete <number>", style="dim"))
    return Group(*parts)


def show_added(added: list[dict], as_json: bool, nothing: str) -> int:
    """Print what was added."""
    if as_json:
        jobcommands._print_json({"added": added})
    elif not added:
        print(nothing)
    else:
        now = time.time()
        print(f"Added {len(added)}:")
        rows = []
        for item in added:
            rows.append((str(item["id"]), clean(item["category"]), due_words(item["due"], now), first_line(item["title"], todo.MAX_TITLE)))
        Console().print(grid(rows))
        print("Not right? retep todo delete <number>, or: retep todo assign date <number> <date>")
    return 0


def run_work(args: list[str], as_json: bool) -> int:
    """work <text>: sort what the person has to do into the list."""
    words, _ = jobcommands._parse(args, [], [], WORK_USAGE)
    text = " ".join(words).strip()
    if not text:
        raise jobcommands._usage(WORK_USAGE)
    if len(text) > MAX_LENGTH:
        print(f"That is too long for one go: {len(text):,} characters. Give at most {MAX_LENGTH:,}.", file=sys.stderr)
        return 1
    _say("Sorting that into your list…")
    answer = client.Client().post("/todos/work", {"text": text}, timeout=READ_TIMEOUT)
    if answer["note"]:
        print(clean(answer["note"]), file=sys.stderr)
    nothing = (
        "Nothing new in that: it is on your list already, or holds no task."
        " To change a day: retep todo assign date <item> <date>"
    )
    return show_added(answer["added"], as_json, nothing)


def run_harvest(args: list[str], as_json: bool) -> int:
    """harvest: find to-dos in what was copied, piped in, or in one mail or note."""
    daemon = client.Client()
    if len(args) == 2 and args[0] in ("mail", "note"):
        if not args[1].isalnum():
            raise jobcommands._usage(HARVEST_USAGE)
        if args[0] == "mail":
            found = daemon.get("/google/mail/" + args[1], timeout=client.OPEN_TIMEOUT)
            about = f"{found['subject']} · {found['from']}"
            if todo.is_blocked(found["from"], daemon.get("/todos/settings")["block"]):
                print("You blocked this sender, so the mail was not sent to Codex. See: retep todo unblock <sender>", file=sys.stderr)
                return 1
            if todo.is_sign_in(found["subject"], found["text"]):
                print("This mail looks like it is about signing in, so it was not sent to Codex.", file=sys.stderr)
                return 1
        else:
            found = daemon.get("/granola/note/" + args[1], timeout=client.OPEN_TIMEOUT)
            about = found["title"]
        text = found["text"]
    elif args:
        raise jobcommands._usage(HARVEST_USAGE)
    elif sys.stdin is not None and not sys.stdin.isatty():
        text = sys.stdin.read()
        about = ""
    else:
        # A terminal cuts long pasted lines, so the clipboard is read instead.
        try:
            text = subprocess.run(["/usr/bin/pbpaste"], capture_output=True, timeout=10, check=True).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            print("The clipboard could not be read.", file=sys.stderr)
            return 1
        about = ""
        if text.strip():
            first = clean(text.strip().split("\n")[0])[:70]
            print(f'On your clipboard: "{first}" ({len(text.split())} words)')
            if not _agrees("Send that to Codex (OpenAI) to find your to-dos? [y/N] "):
                print("Nothing was sent.")
                return 0
    if not text.strip():
        print("There is no text. Copy your notes first, then: retep harvest", file=sys.stderr)
        return 1
    _say("Looking for to-dos…")
    answer = daemon.post("/todos/harvest", {"text": text[:MAX_LENGTH], "about": about}, timeout=READ_TIMEOUT)
    if len(text) > MAX_LENGTH:
        print(f"Only the first {MAX_LENGTH:,} characters were looked through.", file=sys.stderr)
    return show_added(answer["added"], as_json, "No new to-dos in that.")


def run_todo(args: list[str], as_json: bool) -> int:
    """todo: show the list, or change an item in it."""
    daemon = client.Client()
    verb = args[0] if args else ""
    rest = args[1:]
    if verb in ("", "all") and not rest:
        answer = daemon.get("/todos")
        if as_json:
            jobcommands._print_json(answer)
            return 0
        Console().print(render_todos(answer["items"], time.time(), verb == "all", lists_in(answer)))
        undated = 0
        for item in answer["left"]:
            if todo.was_undated(item):
                undated += 1
                continue
            title = first_line(item["title"], todo.MAX_TITLE)
            print(f"Off by itself, because it is no longer open on Canvas: {title}. Not done? retep todo reopen {item['id']}")
        if undated:
            what = "1 Canvas item" if undated == 1 else f"{undated} Canvas items"
            print(f"Off this list, because Canvas gives no due date: {what}. To see what is still open there: retep triage")
        if answer.get("to_sort"):
            print(f"{answer['to_sort']} could use a quick decision: retep triage")
        if answer["error"]:
            print("Problem: " + clean(answer["error"]), file=sys.stderr)
        if verb == "all":
            daemon.post("/todos/seen")
        return 0
    if verb == "add" and rest:
        return run_work(rest, as_json)
    if verb == "done" and rest:
        verb = "complete"
    if verb.lstrip("#").isdecimal() and not rest:
        return _details(daemon, int(verb.lstrip("#")), as_json)
    if verb in ("done", "week") and not rest:
        return _finished(daemon, verb == "week", as_json)
    if verb == "read" and not rest:
        settings = daemon.get("/todos/settings")
        if not settings["mail"] and not settings["granola"]:
            print("Neither mail nor Granola is looked through. Turn it on: retep todo auto mail on", file=sys.stderr)
            return 1
        _say("Looking through new mail and notes…")
        answer = daemon.post("/todos/read", timeout=READ_TIMEOUT)
        if answer["error"]:
            print("Problem: " + clean(answer["error"]), file=sys.stderr)
        return show_added(answer["added"], as_json, "No new to-dos.")
    if verb == "auto" and len(rest) in (0, 2):
        return _auto(daemon, rest, as_json)
    if verb in ("block", "unblock") and rest:
        settings = daemon.post("/todos/settings", {verb: " ".join(rest)})
        if as_json:
            jobcommands._print_json(settings)
        else:
            print("Never sent to Codex, mail from: " + (clean(", ".join(settings["block"])) or "nobody is blocked"))
        return 0
    if verb == "reopen" and len(rest) == 1 and rest[0].isdecimal():
        return _show(daemon.post(f"/todos/{rest[0]}/move", {"state": "open"})["item"], "Open again", as_json)
    if verb in ("complete", "delete", "assign", "move", "run") and rest:
        try:
            return _change(daemon, verb, rest, as_json)
        except ValueError as error:
            print(error, file=sys.stderr)
            return 1
    if verb not in VERBS:
        close = difflib.get_close_matches(verb, VERBS, 1)
        hint = f"Did you mean: retep todo {close[0]}" if close else "To add something: retep todo add <text>. All of it: retep guide todo"
        print(f'There is no "todo {clean(verb)}". {hint}', file=sys.stderr)
        return 2
    raise jobcommands._usage(TODO_USAGE)


def _details(daemon, number: int, as_json: bool) -> int:
    """todo <number>: show all that is known about one item."""
    for item in daemon.get("/todos?done=1")["items"]:
        if item["id"] != number:
            continue
        if as_json:
            jobcommands._print_json({"item": item})
            return 0
        now = time.time()
        rows = [("In", clean(item["category"]))]
        if item["due"] is not None:
            rows.append(("Due", day_words(item["due"], now)))
        if item["project"]:
            rows.append(("Project", clean(item["project"])))
        if item["source"] in FROM:
            about = f": {clean(item['about'])}" if item["about"] else ""
            rows.append(("From", FROM[item["source"]] + about))
        if item["source"] == "canvas":
            rows.append(("Page", clean(item["source_key"])))
        if item["job_id"] and item["job_id"] != "refused":
            rows.append(("Job", clean(item["job_id"])))
        rows.append(("Added", ago(item["created_at"], now)))
        if item["state"] == "done":
            rows.append(("Done", ago(item["finished_at"], now)))
        parts = []
        add_section(parts, f"{number}  {clean(item['title'])}", grid(rows))
        Console().print(Group(*parts))
        return 0
    print(f"There is no item {number}. See them: retep todo all", file=sys.stderr)
    return 1


def _change(daemon, verb: str, rest: list[str], as_json: bool) -> int:
    answer = daemon.get("/todos")
    items = answer["items"]
    if verb in ("complete", "delete"):
        state = {"complete": "done", "delete": "deleted"}[verb]
        moved = []
        for item in todo.find_all(items, " ".join(rest)):
            moved.append(daemon.post(f"/todos/{item['id']}/move", {"state": state})["item"])
        if as_json:
            jobcommands._print_json({"item": moved[0]} if len(moved) == 1 else {"items": moved})
            return 0
        for item in moved:
            _show(item, {"done": "Done", "deleted": "Deleted"}[state], False)
        print(f"To take {'that' if len(moved) == 1 else 'one'} back: retep todo reopen {moved[-1]['id']}")
        return 0
    if verb == "assign":
        if rest[0] == "date":
            rest = rest[1:]
        # A quoted name or date may hold spaces.
        split = todo.split_date(" ".join(rest).split(), time.time())
        if split is None:
            raise ValueError("Which day? For example: retep todo assign date hw5 Jan 3 (or friday, 2027-01-03, none)")
        item = todo.find(items, split[0])
        item = daemon.post(f"/todos/{item['id']}/change", {"due": split[1], "no_due": split[1] is None})["item"]
        return _show(item, "Due " + day_words(item["due"], time.time()) if item["due"] else "No date", as_json)
    if verb == "move":
        # A quoted name or category may hold spaces.
        words = " ".join(rest).split()
        chosen = None
        size = 0
        for category in lists_in(answer):
            length = len(category.split())
            # The longest that fits: one list's name may end in another's.
            if size < length < len(words) and " ".join(words[-length:]).casefold() == category.casefold():
                chosen = category
                size = length
        if chosen is None:
            raise ValueError("End with a category: " + clean(", ".join(lists_in(answer))))
        item = todo.find(items, " ".join(words[:-size]))
        item = daemon.post(f"/todos/{item['id']}/change", {"category": chosen})["item"]
        return _show(item, f"Now in {clean(chosen)}", as_json)
    return _run(todo.find(items, " ".join(rest)))


def _run(item: dict) -> int:
    """Suggest a job for an item, and start it after a yes."""
    from retep import docommand, skydive

    if item["category"] == todo.SKYDIVE:
        return skydive.run_skydive(["--", item["title"]], False)
    if item["source"] == "canvas" or item["category"] == todo.SCHOOL:
        print("Retep starts no agent on coursework. See the assignment: retep assignments")
        return 1
    project = item["project"]
    if project is None:
        if not jobcommands._has_terminal():
            print("It belongs to no project. Start it yourself: retep run <project> " + shlex.quote(clean(item["title"])))
            return 1
        try:
            project = input(f"{clean(item['title'])}\nIn which project? Enter leaves it: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            project = ""
        if not project:
            print("Nothing was started.")
            return 0
    if item["job_id"] and item["job_id"] != "refused":
        job_id = clean(item["job_id"])
        print(f"Job {job_id} was started for this already. See it: retep jobs {job_id}")
    if item["source"] != "you":
        print(f"This came from {FROM[item['source']]}, so somebody else may have worded it. Read it before you start.")

    def started(job_id: str) -> None:
        client.Client().post(f"/todos/{item['id']}/change", {"job_id": job_id})

    return docommand._start(project, item["title"], [], started)


def _finished(daemon, week: bool, as_json: bool) -> int:
    """todo done, or todo week: what was finished, and with week also what slipped and was worked on."""

    def finished(item: dict) -> float:
        return item["finished_at"]

    now = time.time()
    done = []
    slipped = []
    stale = []
    for item in daemon.get("/todos?done=1")["items"]:
        if item["state"] == "done":
            if todo.was_undated(item):
                continue  # Nobody finished it.
            if not week or item["finished_at"] > now - 7 * 86400:
                done.append(item)
        elif item["due"] is not None and item["due"] < now:
            slipped.append(item)
        elif item["due"] is None and item["created_at"] < now - 14 * 86400:
            stale.append(item)
    done.sort(key=finished, reverse=True)
    jobs, projects = _worked_on(daemon, now) if week else ([], [])
    if as_json:
        both = {"done": done, "slipped": slipped, "stale": stale, "jobs": jobs, "projects": projects}
        jobcommands._print_json(both if week else {"done": done})
        return 0
    parts = []
    rows = []
    for item in done[:MAX_DONE]:
        text = first_line(item["title"], todo.MAX_TITLE)
        if item["moved_by"] == "canvas":
            text += "  · no longer open on Canvas"
        rows.append((str(item["id"]), ago(item["finished_at"], now), text))
    add_section(parts, "DONE THIS WEEK" if week else "DONE", grid(rows) if rows else Text("  Nothing yet."))
    if len(done) > MAX_DONE:
        parts.append(Text(f"  and {len(done) - MAX_DONE} more: retep todo done --json", style="dim"))
    if week and slipped:
        add_section(parts, "SLIPPED", grid(rows_of(slipped, now)))
    if week and stale:
        add_section(parts, "OPEN FOR OVER TWO WEEKS, WITHOUT A DATE", grid(rows_of(stale, now)))
    if projects:
        rows = []
        for project in projects[:MAX_WORKED_ON]:
            rows.append((clean(project["name"]), last_activity(project["last_active"], now)))
        add_section(parts, f"PROJECTS WORKED ON ({len(projects)})", grid(rows))
    if jobs:
        rows = []
        for job in jobs[:MAX_WORKED_ON]:
            rows.append(("job " + clean(job["id"]), clean(job["project_name"]), f"{job_state(job, now)} · {first_line(job['prompt'])}"))
        add_section(parts, f"JOBS THAT ENDED ({len(jobs)})", grid(rows))
        parts.append(Text("  Changes that wait for you: retep review", style="dim"))
    Console().print(Group(*parts))
    return 0


def _worked_on(daemon, now: float) -> tuple[list[dict], list[dict]]:
    """Return the jobs that ended in the last week, and the projects with work in it, newest first."""
    jobs = []
    for job in daemon.get("/jobs")["jobs"]:
        if job["state"] in ("succeeded", "failed") and job["finished_at"] > now - 7 * DAY:
            jobs.append(job)
    projects = []
    for project in daemon.get("/status")["active"]:
        if project["last_active"] > now - 7 * DAY:
            projects.append({"name": project["name"], "last_active": project["last_active"]})
    return jobs, projects


def say_if_sent(settings: dict, kind: str) -> None:
    """After something was turned off, say so if a batch of it was already on its way."""
    if settings.get("sending") == kind:
        what = "mail" if kind == "mail" else "meeting notes"
        print(f"One batch of {what} was already on its way to Codex, and cannot be taken back. No other follows.")


def _auto(daemon, rest: list[str], as_json: bool) -> int:
    if rest:
        if rest[0] not in AUTO or rest[1] not in ("on", "off"):
            raise jobcommands._usage(TODO_USAGE)
        settings = daemon.post("/todos/settings", {"name": rest[0], "on": rest[1] == "on"})
    else:
        settings = daemon.get("/todos/settings")
    if as_json:
        jobcommands._print_json(settings)
        return 0
    for name, meaning in AUTO.items():
        print(f"{'on ' if settings[name] else 'off'}  {name:<8} {meaning}.")
    if rest and rest[1] == "off":
        say_if_sent(settings, rest[0])
    if settings["mail"]:
        print("Never sent: newsletters, other tabs, sign-in codes" + "".join(", " + clean(name) for name in settings["block"]) + ".")
    if settings["error"]:
        print("Problem: " + clean(settings["error"]), file=sys.stderr)
        return 1
    return 0


def _show(item: dict, what: str, as_json: bool) -> int:
    if as_json:
        jobcommands._print_json({"item": item})
    else:
        print(f"{what}: {first_line(item['title'], todo.MAX_TITLE)}")
    return 0


def _agrees(question: str) -> bool:
    try:
        return input(question).strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def _say(text: str) -> None:
    if sys.stderr.isatty():
        print(text, file=sys.stderr)
