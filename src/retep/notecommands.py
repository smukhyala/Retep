"""The commands remember, forget and notify."""

import sys
import time
from urllib.parse import quote

from rich.console import Console, Group
from rich.text import Text

from retep import client, evening, jobcommands
from retep.render import add_section, ago, clean, grid

REMEMBER_USAGE = "remember [<project> [<note>]] | remember --everywhere <note> [--json]"
NOTIFY_USAGE = "notify [on | off | test | evening <hour>|off] [--json]"


def render_memories(notes: list[dict], now: float) -> Group:
    """Lay out the notes by project, those for every project first."""
    groups = {}
    for note in notes:
        title = "EVERY PROJECT"
        if not note["everywhere"]:
            title = clean(note["project"] or "a project that is gone").upper()
        row = (str(note["id"]), clean(note["text"]), ago(note["created_at"], now))
        groups.setdefault((not note["everywhere"], title), []).append(row)
    parts = []
    for key in sorted(groups):
        add_section(parts, key[1], grid(groups[key]))
    if not parts:
        parts.append(Text("Nothing yet. Add a note: retep remember <project> <note>"))
    else:
        parts.append(Text("\nEvery new agent job and handoff gets these. Remove one: retep forget <number>", style="dim"))
        parts.append(Text("So that sessions you open yourself do too: retep context setup", style="dim"))
    return Group(*parts)


def run_remember(args: list[str], as_json: bool) -> int:
    """remember: keep a note for the agents, or list the notes."""
    words, options = jobcommands._parse(args, [], ["--everywhere"], REMEMBER_USAGE)
    daemon = client.Client()
    everywhere = "--everywhere" in options
    text = " ".join(words if everywhere else words[1:]).strip()
    if everywhere and not text:
        raise jobcommands._usage(REMEMBER_USAGE)
    if not text:
        path = "/memories"
        if words:
            path += "?project=" + quote(words[0], safe="")
        answer = daemon.get(path)
        if as_json:
            jobcommands._print_json(answer)
        else:
            Console().print(render_memories(answer["memories"], time.time()))
        return 0
    answer = daemon.post("/memories", {"project": None if everywhere else words[0], "text": text})
    if as_json:
        jobcommands._print_json(answer)
        return 0
    note = answer["memory"]
    where = "every project" if everywhere else clean(note["project"])
    print(f"Remembered for {where}: {clean(note['text'])}")
    print(f"Every new agent job there gets it. To remove it: retep forget {note['id']}")
    return 0


def run_forget(args: list[str], as_json: bool) -> int:
    """forget <number>: remove a note."""
    if len(args) != 1 or not args[0].isdecimal():
        raise jobcommands._usage("forget <number> [--json]")
    answer = client.Client().post("/memories/forget", {"id": int(args[0])})
    if as_json:
        jobcommands._print_json(answer)
    else:
        print(f"Forgotten: {clean(answer['memory']['text'])}")
    return 0


def run_notify(args: list[str], as_json: bool) -> int:
    """notify [on | off | test]: notifications on this Mac."""
    daemon = client.Client()
    if not args:
        answer = daemon.get("/notify")
    elif args in (["on"], ["off"]):
        answer = daemon.post("/notify", {"on": args == ["on"]})
    elif args == ["test"]:
        answer = daemon.post("/notify/test")
    elif args[0] == "evening" and len(args) == 2:
        hour = 0 if args[1] == "off" else evening.parse_hour(args[1])
        if hour is None:
            raise jobcommands._usage(NOTIFY_USAGE + "  The hour is from 12 to 23, or such as 7pm")
        answer = daemon.post("/notify", {"evening": hour})
    else:
        raise jobcommands._usage(NOTIFY_USAGE)
    if as_json:
        jobcommands._print_json(answer)
        return 0
    if args == ["test"] and answer["error"] is None:
        print("Sent one. If you do not see it, allow Script Editor in System Settings, Notifications.")
    elif answer["on"]:
        print("Notifications are on: when a job ends or needs you, when a Claude session needs you,")
        print("and when a plan runs low. They show the project and the start of the task.")
        if answer["evening"]:
            print(f"From {answer['evening']}:00, one tells what is due by tomorrow night and habits still open.")
            print("Another hour: retep notify evening 21. Without it: retep notify evening off")
        else:
            print("There is no evening reminder of what is due. For one: retep notify evening 19")
        print("Try it: retep notify test")
    else:
        print("Notifications are off. Turn them on with: retep notify on")
    if answer["error"] is not None:
        print("Problem: " + clean(answer["error"]), file=sys.stderr)
        return 1
    return 0
