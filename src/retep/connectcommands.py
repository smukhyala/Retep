"""The commands about the school folder and Granola: connect them, and show what is there."""

import getpass
import sys
import time
from urllib.parse import quote

from rich.console import Console, Group
from rich.text import Text

from retep import client, todocommands
from retep.render import add_section, ago, clean, first_line, grid

TIMEOUT = 120
MAX_FILES = 20
SCHOOL_STEPS = "Retep reads the names and dates of documents in folders such as Fall2026, and nothing else there."


def run_connect_school(args: list[str], as_json: bool) -> int:
    """connect school <folder> | off."""
    if not args:
        raise _commands().UsageError("connect school <folder> | connect school off [--json]")
    path = None if args == ["off"] else _commands()._absolute(" ".join(args))
    answer = client.Client().post("/school", {"path": path}, timeout=TIMEOUT)
    if as_json:
        _commands()._print_json(answer)
    else:
        print_school(answer)
        if path is not None:
            print(SCHOOL_STEPS)
    return 0


def print_school(answer: dict) -> None:
    """Say in a line or two whether a school folder is chosen."""
    if answer["folder"] is None:
        print("School folder: none. To choose it: retep connect school <folder>")
        return
    print(f"School folder: {clean(answer['folder'])}, {len(answer['courses'])} courses. See them: retep school")
    if answer["error"] is not None:
        print(f"Problem: {clean(answer['error'])}")


def run_school(args: list[str], as_json: bool) -> int:
    """school: list courses by term, and the documents changed last."""
    if args:
        raise _commands().UsageError("school [--json]")
    answer = client.Client().get("/school")
    if as_json:
        _commands()._print_json(answer)
        return 0
    if answer["folder"] is None:
        print_school(answer)
        return 1
    Console().print(render_school(answer, time.time()))
    return 0


def render_school(answer: dict, now: float) -> Group:
    """Lay out the courses of each term, then the newest documents."""
    by_term = {}
    for course in answer["courses"]:
        by_term.setdefault(course["term"], []).append(course)
    parts = []
    for term, courses in by_term.items():
        rows = []
        for course in courses:
            count = f"{course['files']} document{'' if course['files'] == 1 else 's'}"
            name = clean(course["course"]) or "(not in a course)"
            rows.append((name, f"{count} · last changed {ago(course['last_changed'], now)}"))
        add_section(parts, clean(term).upper(), grid(rows))
    rows = []
    for file in answer["files"][:MAX_FILES]:
        rows.append((ago(file["at"], now), first_line(file["path"], 100)))
    if rows:
        add_section(parts, "CHANGED LAST", grid(rows))
    if answer["error"] is not None:
        parts.append(Text(f"\nProblem: {clean(answer['error'])}", style="yellow"))
    elif not parts:
        parts.append(Text("There are no documents in the term folders yet."))
    return Group(*parts)


def run_connect_granola(args: list[str], as_json: bool) -> int:
    """connect granola | connect granola off."""
    if args not in ([], ["off"]):
        raise _commands().UsageError("connect granola [off] [--json]")
    if args:
        answer = client.Client().post("/granola/off", timeout=TIMEOUT)
    else:
        if not sys.stdin.isatty():
            print("This needs a terminal to type the key in.", file=sys.stderr)
            return 1
        print("This reads your Granola notes. It needs a Business or Enterprise plan.", file=sys.stderr)
        print('In Granola, open Connect, then "Personal API keys", and make a key for', file=sys.stderr)
        print("Personal notes only. It is kept in your Mac's Keychain.", file=sys.stderr)
        try:
            key = getpass.getpass("Paste the key (it stays invisible), then Enter: ").strip()
        except (EOFError, KeyboardInterrupt):
            print(file=sys.stderr)
            key = ""
        if not key:
            print("Nothing was changed.", file=sys.stderr)
            return 1
        answer = client.Client().post("/granola", {"key": key}, timeout=TIMEOUT)
    if as_json:
        _commands()._print_json(answer)
    elif args:
        print("Granola is not connected any more, and its key is gone from your Keychain.")
        todocommands.say_if_sent(client.Client().get("/todos/settings"), "granola")
        print("Retep no longer looks for to-dos in your notes. If you connect again, that stays off until you turn it on.")
        print("The key still works until you also revoke it in Granola.")
    else:
        print_granola(answer)
        if answer["auto_ended"]:
            print("This key is another one than before, and may be of another account. So Retep stopped")
            print("sending notes to Codex to find to-dos. To allow it for this key: retep todo auto granola on")
            todocommands.say_if_sent(client.Client().get("/todos/settings"), "granola")
    return 0


def print_granola(answer: dict) -> None:
    """Say in a line or two whether Granola is connected."""
    if not answer["connected"]:
        print("Granola: not connected. To connect it: retep connect granola")
        return
    print(f"Granola: connected, {len(answer['notes'])} notes in the last 30 days. See them: retep notes")
    print("Whether their text goes to Codex to find to-dos is a separate choice: retep todo auto")
    if answer["error"] is not None:
        print(f"Problem: {clean(answer['error'])}")


def run_notes(args: list[str], as_json: bool) -> int:
    """notes [<id>]: list Granola's meeting notes, or open one."""
    if len(args) > 1 or (args and args[0].startswith("-")):
        raise _commands().UsageError("notes [<id>] [--json]")
    if args:
        answer = client.Client().get("/granola/note/" + quote(args[0], safe=""), timeout=client.OPEN_TIMEOUT)
    else:
        answer = client.Client().get("/granola")
        if answer["connected"]:
            answer = client.Client().post("/granola/refresh", timeout=TIMEOUT)
    if as_json:
        _commands()._print_json(answer)
        return 0
    if args:
        Console().print(render_note(answer))
        print(f"\nTo-dos from it: retep harvest note {clean(args[0])}")
        return 0
    if not answer["connected"]:
        print_granola(answer)
        return 1
    now = time.time()
    rows = []
    for note in answer["notes"]:
        rows.append((clean(note["ref"]), ago(note["at"], now), first_line(note["title"], 90)))
    parts = []
    if rows:
        add_section(parts, f"GRANOLA, LAST 30 DAYS ({len(rows)})", grid(rows))
        parts.append(Text("\nTo open one: retep notes <id>", style="dim"))
    else:
        parts.append(Text("Granola has no finished notes from the last 30 days."))
    if answer["error"] is not None:
        parts.append(Text(f"\nProblem: {clean(answer['error'])}", style="yellow"))
    Console().print(Group(*parts))
    return 0


def render_note(note: dict) -> Group:
    """Lay out one opened note."""
    when = time.strftime("%A %d %b, %H:%M", time.localtime(note["at"]))
    parts = [Text("\n" + clean(note["title"]), style="bold"), Text(when, style="dim")]
    if note["people"]:
        people = []
        for person in note["people"]:
            people.append(clean(person))
        parts.append(Text("With " + ", ".join(people), style="dim"))
    parts.append(Text("\n" + (note["text"] or "It has no summary.")))
    return Group(*parts)


def _commands():
    from retep import commands

    return commands
