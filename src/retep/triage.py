"""triage: go through the to-dos that need a decision, one short answer each.

They are late ones, those that Retep found and nobody decided about, old ones without a day, and Canvas work without a
due date, which is not on the list unless the person wants it there. Nothing here asks a model,
starts an agent or sends anything.
"""

import sys
import time

from rich.console import Console, Group
from rich.table import Table
from rich.text import Text

from retep import client, jobcommands, todo
from retep.render import DAY, ago, clean, due_when, first_line

USAGE = "triage [--json]"
STALE_DAYS = 14  # without a day for so long, a to-do is asked about
KEEP_DAYS = 14  # for so long, one that was kept as it is is not asked about again
KINDS = {
    "late": "LATE",
    "new": "FOUND BY RETEP, NOT DECIDED YET",
    "canvas": "ON CANVAS WITHOUT A DUE DATE",
    "stale": "WAITING WITHOUT A DATE",
}
ANSWERS = {
    "d": "done", "done": "done", "x": "drop", "drop": "drop", "delete": "drop", "k": "keep", "keep": "keep",
    "": "skip", "s": "skip", "skip": "skip", "q": "quit", "quit": "quit", "exit": "quit",
}
STATES = {"done": "done", "drop": "deleted"}
SAID = {"done": "Done", "drop": "Dropped", "keep": "Kept"}
HELP = (
    "d  done · x  drop it · k  keep it as it is · a day, such as friday or jan 3 · Enter  skip · q  stop\n"
    "With all, such as x all: the same for the rest of this group."
)


def queue(todos: list[dict], kept: dict[int, float], assignments: list[dict], now: float) -> list[dict]:
    """Return what needs a decision, by the order of KINDS.

    todos are all of them, also finished and deleted ones. kept has when a to-do was last kept as
    it is. Each entry is {"kind", "id", "url", "title", "from", "due", "found_due", "source",
    "created_at"}. id is None for Canvas work that is not on the list, and url is None for all else.
    """
    found = {}
    for kind in KINDS:
        found[kind] = []
    decided = set()
    for item in todos:
        # What Retep itself took off is not decided yet.
        if item["source"] == "canvas" and not todo.was_undated(item):
            decided.add(item["source_key"])
        if item["state"] != "open" or item["category"] == todo.CATEGORIES[-1]:
            continue
        kept_at = kept.get(item["id"], 0.0)
        is_late = item["due"] is not None and item["due"] < now
        # One that was kept, and has become late since, is asked about again.
        is_quiet = kept_at > now - KEEP_DAYS * DAY and not (is_late and item["due"] > kept_at)
        kind = None
        if is_quiet:
            continue
        if is_late:
            kind = "late"
        elif item["source"] in ("mail", "granola") and not _is_decided(item, kept):
            kind = "new"
        elif item["due"] is None and item["created_at"] < now - STALE_DAYS * DAY:
            kind = "stale"
        if kind is not None:
            found[kind].append(
                {
                    "kind": kind, "id": item["id"], "url": None, "title": item["title"], "from": item["about"],
                    "due": item["due"], "found_due": item["found_due"], "source": item["source"],
                    "created_at": item["created_at"],
                }
            )
    for work in assignments:
        if work["due_at"] is None and work["url"] not in decided:
            decided.add(work["url"])
            found["canvas"].append(
                {
                    "kind": "canvas", "id": None, "url": work["url"], "title": f"{work['name']} ({work['course']})",
                    "from": work["course"], "due": None, "found_due": None, "source": "canvas", "created_at": None,
                }
            )

    def by_day(entry: dict) -> tuple:
        # What was due last is the likeliest to matter still.
        return -(entry["due"] or 0), entry["id"] or 0

    entries = []
    for kind in KINDS:
        entries += sorted(found[kind], key=by_day)
    return entries


def _is_decided(item: dict, kept: dict[int, float]) -> bool:
    """Say whether the person ever decided about a to-do that Retep found.

    The mark "new" does not tell: it goes when the list is shown, and looking decides nothing.
    """
    has_own_day = item["due"] != item["found_due"]  # Older versions noted no choice of a day.
    return item["id"] in kept or item["moved_by"] == "you" or has_own_day


def read_answer(text: str, now: float) -> tuple[str, float | None, bool] | None:
    """Return what to do, the day, and whether for the whole group. None if it is not understood."""
    words = text.casefold().split()
    for_all = len(words) > 1 and words[-1] == "all"
    if for_all:
        words = words[:-1]
    action = ANSWERS.get(" ".join(words))
    if action is not None:
        return action, None, for_all
    due = todo.parse_date(" ".join(words), now)
    return None if due is None else ("date", due, for_all)


def decide(daemon, entry: dict, action: str, due: float | None) -> dict:
    """Carry out a decision, in one request that is saved as a whole or not at all, and return the to-do."""
    decision = {"state": STATES.get(action, "open"), "due": due}
    if entry["url"] is not None:
        return daemon.post("/todos/canvas", {"url": entry["url"], **decision})["item"]
    return daemon.post(f"/todos/{entry['id']}/decide", decision)["item"]


def run_triage(args: list[str], as_json: bool) -> int:
    """triage: ask about each to-do that needs a decision. Without a terminal, or with --json, only list them."""
    if args:
        raise jobcommands._usage(USAGE)
    daemon = client.Client()
    entries = daemon.get("/todos/triage")["entries"]
    if as_json:
        jobcommands._print_json({"entries": entries})
        return 0
    if not entries:
        print("Nothing needs a decision. Your list: retep todo")
        return 0
    console = Console()
    if not jobcommands._has_terminal():
        console.print(render_list(entries, time.time()))
        print("To decide about them, run this in a terminal.")
        return 0
    console.print(Text(f"\n{_count(len(entries))} to decide. Every answer counts at once, so you can stop at any time."))
    console.print(Text(HELP, style="dim"))
    return _ask_each(daemon, console, entries)


def _ask_each(daemon, console: Console, entries: list[dict]) -> int:
    counts = {"done": 0, "drop": 0, "keep": 0, "date": 0}
    failed = 0
    last_taken = None
    place = 0
    kind = None
    while place < len(entries):
        entry = entries[place]
        now = time.time()
        if entry["kind"] != kind:
            kind = entry["kind"]
            console.print(Text("\n" + KINDS[kind], style="bold"))
        console.print(_card(entry, place + 1, len(entries), now))
        try:
            answer = read_answer(input("  > "), time.time())
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if answer is None:
            console.print(Text("  Not understood.\n" + HELP, style="yellow"))
            continue
        action, due, for_all = answer
        if action == "quit":
            break
        group = [entry]
        if for_all:
            group = []
            for other in entries[place:]:
                if other["kind"] == kind:
                    group.append(other)
        if for_all and action != "skip" and not _is_sure(action, due, len(group)):
            continue
        if action == "skip":
            place += len(group)
            continue
        for each in group:
            place += 1
            try:
                item = decide(daemon, each, action, due)
            except client.RequestFailed as error:
                failed += 1
                print(f"  Not saved: {first_line(each['title'], 70)}: {clean(error)}", file=sys.stderr)
                continue
            except client.DaemonUnavailable as error:
                # Without an answer, nobody knows about this one. Those before it are saved.
                sent = type(error) is client.NoAnswer
                what = "No answer came, so this may or may not be saved" if sent else "Not saved, because Retep's daemon is gone"
                print(f"  {what}: {first_line(each['title'], 70)}", file=sys.stderr)
                _sum_up(counts, len(entries) - place + 1, last_taken)
                return 3
            counts[action] += 1
            if action in ("done", "drop"):
                last_taken = item["id"]
            said = SAID.get(action) or due_when(item, time.time()).capitalize()
            console.print(Text(f"  {said}: {first_line(item['title'], 80)}", style="dim"))
    _sum_up(counts, len(entries) - place, last_taken)
    return 1 if failed else 0


def _is_sure(action: str, due: float | None, number: int) -> bool:
    what = {"done": "Mark {} as done?", "drop": "Drop {}?", "keep": "Keep {} as they are?"}.get(action)
    if what is None:
        what = "Give {} the date " + time.strftime("%a %d %b", time.localtime(due)) + "?"
    try:
        return input("  " + what.format(_count(number)) + " [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def _sum_up(counts: dict[str, int], left: int, last_taken: int | None) -> None:
    told = []
    for action, words in (("done", "done"), ("date", "given a date"), ("keep", "kept"), ("drop", "dropped")):
        if counts[action]:
            told.append(f"{counts[action]} {words}")
    print("\n" + (", ".join(told).capitalize() if told else "Nothing was changed") + ".", end="")
    print(f" {left} not looked at yet: retep triage" if left else "")
    if last_taken is not None:
        print(f"To take the last one back: retep todo reopen {last_taken}")


def render_list(entries: list[dict], now: float) -> Group:
    """Lay out all that needs a decision, by why."""
    parts = []
    kind = None
    for number, entry in enumerate(entries, 1):
        if entry["kind"] != kind:
            kind = entry["kind"]
            parts.append(Text("\n" + KINDS[kind], style="bold"))
        parts.append(_card(entry, number, len(entries), now))
    return Group(*parts)


def _card(entry: dict, number: int, total: int, now: float) -> Table:
    """Return a to-do and, below it, why it is asked about."""
    about = {
        "late": due_when(entry, now),
        "new": f"found in {'your mail' if entry['source'] == 'mail' else 'a meeting note' if entry['source'] == 'granola' else 'a text'}",
        "canvas": "Canvas cannot say whether it still counts. Keep puts it on your list",
        "stale": f"added {ago(entry['created_at'], now)}" if entry["created_at"] else "",
    }[entry["kind"]]
    if entry["kind"] == "new":
        if entry["due"] is not None:
            about += f", {due_when(entry, now)}"
        if entry["from"]:
            about += f": {first_line(entry['from'], 70)}"
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column()
    table.add_row(Text(f"  {number}/{total}", style="dim"), Text(first_line(entry["title"], todo.MAX_TITLE)))
    table.add_row("", Text(about, style="dim"))
    return table


def _count(number: int) -> str:
    return "1 item" if number == 1 else f"{number} items"
