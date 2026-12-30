"""The commands about Canvas. Each takes (args, as_json), prints, and returns an exit code.

commands imports this module to build its table, so this module imports commands only
inside functions.
"""

import getpass
import sys
import time

from rich.console import Console, Group
from rich.text import Text

from retep import canvas, client, connectcommands, googlecommands
from retep.collectors.google import confirmation
from retep.render import add_section, age, clean, due_rows, grid

ASK_SITE = "Your school's Canvas address, such as canvas.example.edu:"
NO_TERMINAL = "This needs a terminal to type the token in."
# Every course is asked, one after another.
CANVAS_TIMEOUT = 300
CONNECT_USAGE = (
    "connect [canvas [site | off] | google [...] | granola [off] | school <folder>] [--json]"
)
MAX_ROWS = 25
SLOW_SECONDS = 60  # after this, what is known is shown instead
FRESH_SECONDS = 120  # Canvas takes many seconds to answer, so what is newer is shown as it is


def run_connect(args: list[str], as_json: bool) -> int:
    """connect [canvas [site | off] | google [...]]: show, make or end a connection."""
    if args and args[0] == "google":
        return googlecommands.run_connect_google(args[1:], as_json)
    if args and args[0] == "granola":
        return connectcommands.run_connect_granola(args[1:], as_json)
    if args and args[0] == "school":
        return connectcommands.run_connect_school(args[1:], as_json)
    if len(args) > 2 or (args and args[0] != "canvas"):
        raise _commands().UsageError(CONNECT_USAGE)
    if not args:
        answer = client.Client().get("/canvas")
        google_answer = client.Client().get("/google")
        granola_answer = client.Client().get("/granola")
        school_answer = client.Client().get("/school")
        if as_json:
            answer = {
                "canvas": answer, "google": google_answer,
                "granola": granola_answer, "school": school_answer,
            }
    elif args[1:] == ["off"]:
        answer = client.Client().post("/canvas/off", timeout=CANVAS_TIMEOUT)
    else:
        given = args[1] if len(args) == 2 else _known_site()
        if given is None:
            return 1
        try:
            site = canvas.site_of(given)
        except ValueError as error:
            print(error, file=sys.stderr)
            return 2
        token = _ask_token(site)
        if token is None:
            return 1
        body = {"site": site, "token": token}
        answer = client.Client().post("/canvas", body, timeout=CANVAS_TIMEOUT)
    if as_json:
        _commands()._print_json(answer)
        return 0
    if args[1:] == ["off"]:
        print("Canvas is not connected any more, and its token is gone from your Keychain.")
        print("The token still works until you also delete it in Canvas: Account > Settings.")
    elif answer["site"] is None:
        print("Canvas: not connected. To connect it: retep connect canvas")
    else:
        print(f"Canvas: connected to {clean(answer['site'])}")
        if answer["error"] is not None:
            print(f"Problem: {clean(answer['error'])}")
        else:
            print(f"{len(answer['assignments'])} open assignments. See them: retep assignments")
    if not args:
        googlecommands.print_accounts(google_answer)
        connectcommands.print_granola(granola_answer)
        connectcommands.print_school(school_answer)
        print("Gradescope and Pensieve: no way in for students. See: retep guide connect")
    return 0


def _known_site() -> str | None:
    """Return the address that is connected, or else ask for it. None means there is none."""
    if not sys.stdin.isatty():
        print(NO_TERMINAL, file=sys.stderr)
        return None
    site = client.Client().get("/canvas")["site"]
    if site is not None:
        return site
    print(ASK_SITE, end=" ", file=sys.stderr, flush=True)
    try:
        site = input().strip()
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        site = ""
    if not site:
        print("Nothing was changed.", file=sys.stderr)
        return None
    return site


def _ask_token(site: str) -> str | None:
    """Explain, then read the token without showing it. None means there is none."""
    if not sys.stdin.isatty():
        print(NO_TERMINAL, file=sys.stderr)
        return None
    print(f"This connects Retep to your Canvas at {site}, for reading only.", file=sys.stderr)
    print("The token is kept in your Mac's Keychain, and sent to that site alone.", file=sys.stderr)
    try:
        token = getpass.getpass("Paste your token (it stays invisible), then Enter: ").strip()
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        token = ""
    if not token:
        print("Nothing was changed.", file=sys.stderr)
        return None
    print("Asking Canvas...", file=sys.stderr)
    return token


def run_assignments(args: list[str], as_json: bool) -> int:
    """assignments [--refresh]: list what is not handed in."""
    if args not in ([], ["--refresh"]):
        raise _commands().UsageError("assignments [--refresh] [--json]")
    _commands().tell_waiting("Asking Canvas, which takes a while…")
    answer = fresh_assignments(now=bool(args))
    if as_json:
        _commands()._print_json(answer)
        return 0
    if answer["site"] is None:
        print("Canvas is not connected. To connect it: retep connect canvas")
        return 1
    # Gradescope tells nobody but the person's mail that something was handed in.
    mails = client.Client().get("/google")["course_mail"]
    for assignment in answer["assignments"]:
        found = confirmation(assignment["name"], mails) if assignment["elsewhere"] else None
        if found is not None:
            when = age(found["at"], time.time())
            assignment["name"] += f" · mail says submitted {when}, check that it is this course"
    Console().print(render_assignments(answer, time.time()))
    if answer["assignments"]:
        print("With your other to-dos: retep todo")
    return 0


def fresh_assignments(now: bool = False) -> dict:
    """Return what GET /canvas does, after asking Canvas if that is old, or in any case with now.

    Without now, a slow Canvas is not waited for: the daemon goes on asking it.
    """
    daemon = client.Client()
    if now:
        return daemon.post("/canvas/refresh", timeout=CANVAS_TIMEOUT)
    answer = daemon.get("/canvas")
    checked_at = answer["checked_at"]
    if answer["site"] is None:
        return answer
    if checked_at is not None and time.time() - checked_at < FRESH_SECONDS:
        return answer
    try:
        return daemon.post("/canvas/refresh", timeout=SLOW_SECONDS)
    except client.NoAnswer:
        answer["error"] = "Canvas is slow to answer. This is from earlier. Try again in a minute."
        return answer


def render_assignments(answer: dict, now: float) -> Group:
    """Lay out open assignments by what they ask of the person."""
    overdue = []
    upcoming = []
    unsure = []
    undated = []
    for assignment in answer["assignments"]:
        if assignment["due_at"] is None:
            undated.append(assignment)
        elif assignment["due_at"] >= now:
            upcoming.append(assignment)
        elif assignment["elsewhere"] and not assignment["missing"]:
            unsure.append(assignment)
        else:
            overdue.append(assignment)
    parts = []
    _add(parts, "OVERDUE", overdue, now, newest_first=True)
    _add(parts, "DUE", upcoming, now)
    _add(parts, "PAST, AND CANVAS CANNOT TELL IF YOU DID IT", unsure, now, newest_first=True)
    _add(parts, "NO DUE DATE", undated, now)
    if not answer["assignments"] and answer["error"] is None:
        parts.append(Text("Canvas shows nothing left to hand in."))
    if answer["closed"]:
        names = ", ".join(answer["closed"])
        parts.append(Text(f"\nCanvas does not show the assignments of: {clean(names)}", style="dim"))
    if answer["error"] is not None:
        parts.append(Text(f"\nProblem: {clean(answer['error'])}", style="yellow"))
    if answer["checked_at"] is not None:
        parts.append(Text(f"\nFrom Canvas, {age(answer['checked_at'], now)}", style="dim"))
    return Group(*parts)


def _add(parts: list, title: str, found: list[dict], now: float, newest_first: bool = False) -> None:
    if not found:
        return
    rows = due_rows(found, now, newest_first)
    add_section(parts, f"{title} ({len(found)})", grid(rows[:MAX_ROWS]))
    if len(rows) > MAX_ROWS:
        parts.append(Text(f"  and {len(rows) - MAX_ROWS} more: retep assignments --json", style="dim"))


def _commands():
    from retep import commands

    return commands
