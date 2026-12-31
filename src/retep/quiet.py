"""quiet: projects that were left without a word. Each gets one question: go on, park, or drop.

Parking keeps where the person was, as `back` tells it, so that it is still known months later.
"""

import json
import os
import shlex
import sys
import time

from rich.console import Console, Group
from rich.text import Text

from retep import client, jobcommands, paths, whereleft
from retep.render import DAY, add_section, clean, grid, last_activity

USAGE = "quiet | quiet park <project> [note] [--json]"
RECENT = 180 * DAY  # what was left longer ago is only asked about if work is unfinished there
ASK_AGAIN = 14 * DAY  # after "go on"
AT_ONCE = 5
TIMEOUT = 150
QUESTION = "  c go on · p park it · d drop it · Enter later · q quit: "


def waiting(view: dict, left: dict[str, str], decided: dict[str, dict], now: float) -> list[dict]:
    """Return the projects to ask about, the one left last first, as {"project", "at", "left"}.

    view is a GET /status answer, left what is unfinished by project, and decided as load has it.
    """
    found = []
    for name in view.get("quiet", []):
        at = view.get("quiet_last_active", {}).get(name, 0)
        if at <= 0 or view.get("marks", {}).get(name) is False:
            continue
        if at < now - RECENT and name not in left:
            continue
        choice = decided.get(name)
        if choice is not None and choice["at"] >= at:
            if choice["choice"] != "continue" or now - choice["at"] < ASK_AGAIN:
                continue
        found.append({"project": name, "at": at, "left": left.get(name, "")})
    return sorted(found, key=lambda one: one["at"], reverse=True)


def look(view: dict, now: float) -> list[dict]:
    """Return what waiting does, with what is stored."""
    left = {}
    for one in whereleft.left_unfinished(now):
        left[one["project"]] = one["left"]
    return waiting(view, left, load(), now)


def load() -> dict[str, dict]:
    """Return what the person decided, by project: {"choice": "continue" | "park" | "drop", "at"}."""
    try:
        return json.loads((paths.location() / "quiet.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _decide(name: str, choice: str) -> None:
    decided = load()
    decided[name] = {"choice": choice, "at": time.time()}
    target = paths.home() / "quiet.json"
    temporary = target.with_suffix(".json.new")
    temporary.write_text(json.dumps(decided, indent=1), encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, target)


def run_quiet(args: list[str], as_json: bool) -> int:
    """quiet: ask about each project that was left, or park one."""
    daemon = client.Client()
    if args[:1] == ["park"] and len(args) > 1:
        return _park(daemon, args[1], " ".join(args[2:]), as_json)
    if args:
        raise jobcommands._usage(USAGE)
    now = time.time()
    found = look(jobcommands._commands().fresh_status(daemon, say=True), now)
    if as_json:
        jobcommands._print_json({"quiet": found})
        return 0
    if not found:
        print("No project was left without a word.")
        return 0
    if not jobcommands._has_terminal():
        rows = []
        for one in found:
            rows.append((clean(one["project"]), _about(one, now)))
        parts = []
        add_section(parts, "GONE QUIET", grid(rows))
        parts.append(Text("\nDecide about them in a terminal: retep quiet", style="dim"))
        Console().print(Group(*parts))
        return 0
    for one in found[:AT_ONCE]:
        name = one["project"]
        print(f"\n{clean(name)} · {_about(one, now)}")
        try:
            typed = input(QUESTION).strip().lower()
            if typed == "q":
                return 0
            if typed == "p":
                _park(daemon, name, input("  A note to yourself, or Enter: ").strip(), False)
            elif typed == "d":
                daemon.post("/projects/mark", {"name": name, "active": False})
                _decide(name, "drop")
                print(f"  Dropped. Its files stay. To take it back: retep status project {_quoted(name)} auto")
            elif typed == "c":
                _decide(name, "continue")
                print(f"  Where you were: retep back {_quoted(name)}")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
    if len(found) > AT_ONCE:
        print(f"\n{len(found) - AT_ONCE} more: retep quiet")
    return 0


def _about(one: dict, now: float) -> str:
    words = last_activity(one["at"], now)
    return f"{words} · {one['left']}" if one["left"] else words


def _quoted(name: str) -> str:
    return shlex.quote(clean(name))


def _park(daemon, name: str, note: str, as_json: bool) -> int:
    jobcommands._commands().tell_waiting("Keeping where you were…")
    try:
        parked = daemon.post("/projects/park", {"name": name, "note": note}, timeout=TIMEOUT)
    except client.RequestFailed as error:
        print(clean(error), file=sys.stderr)
        return 1
    _decide(parked["project"], "park")
    if as_json:
        jobcommands._print_json(parked)
        return 0
    if parked["error"] is not None:
        print(f"  Codex could not tell the story, so only the note is kept: {clean(parked['error'])}")
    print(f"  Parked. When you are back: retep back {_quoted(parked['project'])}")
    return 0
