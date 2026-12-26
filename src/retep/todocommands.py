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
from retep.render import add_section, ago, clean, first_line, grid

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
SOON_DAYS = 7
LATE_DAYS = 7  # Canvas often cannot tell that something was done, so older work leaves the short list
MAX_SHORT = 15
MAX_DONE = 40
FROM = {"mail": "mail", "granola": "Granola", "canvas": "Canvas", "paste": "pasted text"}
AUTO = {
    "mail": "The text of Primary mail goes to Codex (OpenAI) to find to-dos",
    "granola": "The text of new Granola notes goes to Codex (OpenAI) to find to-dos",
    "jobs": "Read-only agent jobs start by themselves for to-dos you typed, up to 3 a day",
}


def due_words(due: float | None, now: float) -> str:
    """Say when something is due, by days on the person's calendar."""
    if due is None:
        return ""
    day = date.fromtimestamp(due)
    days = (day - date.fromtimestamp(now)).days
    if days < 0:
        return f"{-days} day{'' if days == -1 else 's'} late"
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    if days < 7:
        return day.strftime("%A")
    return f"{day.day} {day.strftime('%b')}" + ("" if day.year == date.fromtimestamp(now).year else f" {day.year}")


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
        if item["source"] in FROM:
            notes.append("from " + FROM[item["source"]])
        if item["job_id"] and item["job_id"] != "refused":
            notes.append(f"job {clean(item['job_id'])}")
        if item["is_new"]:
            notes.insert(0, "new")
        if notes:
            text += "  · " + " · ".join(notes)
        rows.append((str(item["id"]), due_words(item["due"], now), text))
    return rows


def render_todos(items: list[dict], now: float, everything: bool) -> Group:
    """Lay out open to-dos: the most pressing ones, or all by category."""
    parts = []
    if not items:
        return Group(Text("Nothing to do. Add something: retep work <what you need to do>"))
    if not everything:
        pressing = []
        later = []
        rest = 0
        for item in sorted(items, key=order):
            soon = item["due"] is not None and item["due"] < now + SOON_DAYS * 86400
            if item["source"] == "canvas" and soon and item["due"] < now - LATE_DAYS * 86400:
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
        for category in todo.CATEGORIES:
            some = []
            for item in items:
                if item["category"] == category:
                    some.append(item)
            if some:
                add_section(parts, f"{category.upper()} ({len(some)})", grid(rows_of(some, now)))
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
        Console().print(render_todos(answer["items"], time.time(), verb == "all"))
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
    items = daemon.get("/todos")["items"]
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
        for category in todo.CATEGORIES:
            size = len(category.split())
            if len(rest) > size and " ".join(rest[-size:]).casefold() == category.casefold():
                item = todo.find(items, " ".join(rest[:-size]))
                item = daemon.post(f"/todos/{item['id']}/change", {"category": category})["item"]
                return _show(item, f"Now in {category}", as_json)
        raise ValueError("End with a category: " + ", ".join(todo.CATEGORIES))
    return _run(todo.find(items, " ".join(rest)))


def _run(item: dict) -> int:
    """Suggest a job for an item, and start it after a yes."""
    from retep import docommand, skydive

    if item["category"] == todo.CATEGORIES[-1]:
        return skydive.run_skydive(["--", item["title"]], False)
    if item["source"] == "canvas" or item["category"] == "School":
        print("Retep starts no agent on coursework. See the assignment: retep assignments")
        return 1
    if item["project"] is None:
        print("It belongs to no project. Start it yourself: retep run <project> " + shlex.quote(clean(item["title"])))
        return 1
    if item["source"] != "you":
        print(f"This came from {FROM[item['source']]}, so somebody else may have worded it. Read it before you start.")
    return docommand._start(item["project"], item["title"], [])


def _finished(daemon, week: bool, as_json: bool) -> int:

    def finished(item: dict) -> float:
        return item["finished_at"]

    now = time.time()
    done = []
    slipped = []
    stale = []
    for item in daemon.get("/todos?done=1")["items"]:
        if item["state"] == "done":
            if not week or item["finished_at"] > now - 7 * 86400:
                done.append(item)
        elif item["due"] is not None and item["due"] < now:
            slipped.append(item)
        elif item["due"] is None and item["created_at"] < now - 14 * 86400:
            stale.append(item)
    done.sort(key=finished, reverse=True)
    if as_json:
        jobcommands._print_json({"done": done, "slipped": slipped, "stale": stale} if week else {"done": done})
        return 0
    parts = []
    rows = []
    for item in done[:MAX_DONE]:
        rows.append((str(item["id"]), ago(item["finished_at"], now), first_line(item["title"], todo.MAX_TITLE)))
    add_section(parts, "DONE THIS WEEK" if week else "DONE", grid(rows) if rows else Text("  Nothing yet."))
    if len(done) > MAX_DONE:
        parts.append(Text(f"  and {len(done) - MAX_DONE} more: retep todo done --json", style="dim"))
    if week and slipped:
        add_section(parts, "SLIPPED", grid(rows_of(slipped, now)))
    if week and stale:
        add_section(parts, "OPEN FOR OVER TWO WEEKS, WITHOUT A DATE", grid(rows_of(stale, now)))
    Console().print(Group(*parts))
    return 0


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
