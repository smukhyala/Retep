"""The commands about Google. Each takes (args, as_json), prints, and returns an exit code.

commands imports this module to build its table, so this module imports commands only
inside functions.
"""

import shlex
import sys
import time
import webbrowser
from pathlib import Path

from rich.console import Console, Group
from rich.text import Text

from retep import client, google, keychain
from retep.collectors.google import pack, secret_name, unpack
from retep.render import add_section, age, clean, event_rows, grid, mail_rows

# The first time, up to 150 messages are asked for one by one.
GOOGLE_TIMEOUT = 300
SETUP_PAGE = "https://console.cloud.google.com/auth/overview/personal"
GMAIL_PAGE = "https://console.cloud.google.com/apis/library/gmail.googleapis.com"
CALENDAR_PAGE = "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com"
USAGE = "connect google [<downloaded file> | <address> | off [<address>]] [--json]"
STEPS = f"""\
This connects Gmail and Google Calendar, for reading only. Retep sees who wrote and the
subject of a message, but cannot open it. The first time, Google needs three things from you.
Use the account you want to connect for all of them.

  1. Make your own private Google client:
     {SETUP_PAGE}
     Choose "Desktop app", continue, and press "Download JSON".

  2. In the same project, press Enable on both pages:
     {GMAIL_PAGE}
     {CALENDAR_PAGE}

  3. Drag the downloaded file into this window.
"""


def run_connect_google(args: list[str], as_json: bool) -> int:
    """Sign in to an account, or take one away. args are what follows "connect google"."""
    if args[:1] == ["off"] and len(args) <= 2:
        return _disconnect(args[1:], as_json)
    if len(args) > 1:
        raise _commands().UsageError(USAGE)
    if not sys.stdin.isatty():
        print("This needs a terminal, and a browser on this Mac.", file=sys.stderr)
        return 1
    given = args[0] if args else None
    if given is None:
        print(STEPS, file=sys.stderr)
        given = _ask_file()
        if given is None:
            print("Nothing was changed.", file=sys.stderr)
            return 1
    try:
        google_client, file = _find_client(given)
        sign_in = google.SignIn(google_client)
        print("\nSign in on the page that opens, and tick every box. If none opens:", file=sys.stderr)
        print(sign_in.url + "\n", file=sys.stderr)
        webbrowser.open(sign_in.url)
        kept = sign_in.wait()
    except (google.GoogleError, keychain.KeychainError) as error:
        print(clean(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nNothing was changed.", file=sys.stderr)
        return 1
    print("Signed in. Reading your calendar and mail headers...", file=sys.stderr)
    answer = client.Client().post("/google", {"kept": pack(kept)}, timeout=GOOGLE_TIMEOUT)
    if as_json:
        _commands()._print_json(answer)
        return 0
    print_accounts(answer)
    print("See them: retep calendar, retep mail")
    if file is not None:
        print(f"You can delete {clean(file)} now. Retep keeps what it needs in your Keychain.")
    return 0


def _ask_file() -> str | None:
    try:
        text = input("File: ").strip()
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        return None
    if not text:
        return None
    try:
        # Dragged in, a path has backslashes or quotation marks.
        return shlex.split(text)[0]
    except ValueError:
        return text


def _find_client(given: str) -> tuple[dict, Path | None]:
    """Return the Google client in a file, or that of an account connected before."""
    if "@" in given and "/" not in given:
        text = keychain.load(secret_name(given.lower()))
        if text is None:
            raise google.GoogleError(f"{given} was not connected before. Run: retep connect google")
        return unpack(text)["client"], None
    file = Path(given).expanduser().absolute()
    return google.read_client(file), file


def _disconnect(args: list[str], as_json: bool) -> int:
    daemon_client = client.Client()
    if args:
        address = args[0]
    else:
        accounts = daemon_client.get("/google")["accounts"]
        if len(accounts) != 1:
            print("Say which account: retep connect google off <address>", file=sys.stderr)
            return 2
        address = accounts[0]["account"]
    answer = daemon_client.post("/google/off", {"account": address}, timeout=GOOGLE_TIMEOUT)
    if as_json:
        _commands()._print_json(answer)
        return 0
    print(f"{clean(address)} is not connected any more, and its sign-in is gone from this Mac.")
    print("To check on Google's side: https://myaccount.google.com/connections")
    return 0


def print_accounts(answer: dict) -> None:
    """Say which accounts are connected, and what is wrong with them."""
    for account in answer["accounts"]:
        print(f"Google: connected to {clean(account['account'])}")
        if account["error"] is not None:
            print(f"Problem: {clean(account['error'])}")
    if answer["error"] is not None:
        print(f"Problem: {clean(answer['error'])}")
    if not answer["accounts"] and answer["error"] is None:
        print("Google: not connected. To connect Gmail and Calendar: retep connect google")


def run_calendar(args: list[str], as_json: bool) -> int:
    """calendar [--refresh]: list what is coming up."""
    return _show(args, as_json, "calendar", "events", render_calendar)


def run_mail(args: list[str], as_json: bool) -> int:
    """mail [--refresh]: list unread mail, without promotions."""
    return _show(args, as_json, "mail", "mail", render_mail)


def _show(args: list[str], as_json: bool, name: str, key: str, render) -> int:
    if args not in ([], ["--refresh"]):
        raise _commands().UsageError(f"{name} [--refresh] [--json]")
    if args:
        answer = client.Client().post("/google/refresh", timeout=GOOGLE_TIMEOUT)
    else:
        answer = client.Client().get("/google")
    if as_json:
        _commands()._print_json({key: answer[key], "accounts": answer["accounts"]})
        return 0
    if not answer["accounts"]:
        print_accounts(answer)
        return 1
    now = time.time()
    Console().print(Group(render(answer, now), *_footer(answer, now)))
    return 0


def render_calendar(answer: dict, now: float) -> Group:
    """Lay out the coming events, with a section for each day."""
    days = {}

    def begin(event: dict) -> tuple[float, bool]:
        return event["start"], not event["all_day"]

    for event in sorted(answer["events"], key=begin):
        if event["end"] <= now:
            continue
        # What has begun counts as today's.
        day = time.localtime(max(event["start"], now))
        title = f"{time.strftime('%A', day)}, {day.tm_mday} {time.strftime('%b', day)}"
        days.setdefault(title, []).append(event)
    parts = []
    for title, events in days.items():
        add_section(parts, title.upper(), grid(event_rows(events, now, with_day=False)))
    if not days:
        parts.append(Text(f"Nothing in the next {google.DAYS_AHEAD} days."))
    return Group(*parts)


def render_mail(answer: dict, now: float) -> Group:
    """Lay out unread mail: what Gmail calls important first."""
    important = []
    other = []
    for mail in answer["mail"]:
        if mail["important"]:
            important.append(mail)
        else:
            other.append(mail)
    parts = []
    if important:
        add_section(parts, f"UNREAD, IMPORTANT ({len(important)})", grid(mail_rows(important, now)))
    if other:
        add_section(parts, f"UNREAD ({len(other)})", grid(mail_rows(other, now)))
    if answer["course_mail"]:
        title = "FROM GRADESCOPE AND PENSIEVE, LAST 30 DAYS"
        add_section(parts, title, grid(mail_rows(answer["course_mail"], now)))
    if not parts:
        parts.append(Text("No unread mail, apart from promotions."))
    return Group(*parts)


def _footer(answer: dict, now: float) -> list[Text]:
    lines = []
    for account in answer["accounts"]:
        if account["error"] is not None:
            problem = f"\nProblem with {clean(account['account'])}: {clean(account['error'])}"
            lines.append(Text(problem, style="yellow"))
        if account["read_at"] is not None:
            read = f"\n{clean(account['account'])}, {age(account['read_at'], now)}"
            lines.append(Text(read, style="dim"))
    return lines


def _commands():
    from retep import commands

    return commands
