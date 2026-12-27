"""The commands about Google. Each takes (args, as_json), prints, and returns an exit code.

commands imports this module to build its table, so this module imports commands only
inside functions.
"""

import shlex
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote

from rich.console import Console, Group
from rich.text import Text

from retep import client, google, keychain, plaintext, todocommands
from retep.collectors.google import pack, secret_name, unpack
from retep.render import add_section, age, clean, event_rows, first_line, grid, mail_rows, primary

# The first time, up to 150 messages are asked for one by one.
GOOGLE_TIMEOUT = 300
SETUP_PAGE = "https://console.cloud.google.com/auth/overview/personal"
GMAIL_PAGE = "https://console.cloud.google.com/apis/library/gmail.googleapis.com"
CALENDAR_PAGE = "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com"
DAY = 24 * 3600
WEEK = 7 * DAY
MAIL_ONLY = "--mail-only"
USAGE = (
    "connect google [<downloaded file> | add | <address>] [--mail-only]"
    " | connect google off [<address>] [--json]"
)
CALENDAR_USAGE = "calendar [day | week | all | <id> | --refresh] [--json]"
MAIL_USAGE = "mail [<id> | --all | --refresh] [--json]"
ANSWERS = {"accepted": "yes", "declined": "no", "tentative": "maybe"}
STEPS = f"""\
This connects Gmail and Google Calendar, for reading only: Retep cannot send, change or delete
anything. It opens a message only when you ask, and does not keep what it says. The first time,
Google needs three things from you. Use the account you want to connect for all of them.

  1. Make your own private Google client:
     {SETUP_PAGE}
     Choose "Desktop app", continue, and press "Download JSON".

  2. In the same project, press Enable on both pages:
     {GMAIL_PAGE}
     {CALENDAR_PAGE}

  3. Drag the downloaded file into this window.
"""
ADD_STEPS = """\
Each account needs its own Google client, because Google lets only the account that made a
Personal client sign in with it. In the browser, first switch to the account you want to add.
A school or work account may not be allowed to make one.
"""
MAIL_ONLY_NOTE = "Only mail is asked for, so skip the calendar page in step 2.\n"


def run_connect_google(args: list[str], as_json: bool) -> int:
    """Sign in to an account, or take one away. args are what follows "connect google"."""
    if args[:1] == ["off"] and len(args) <= 2:
        return _disconnect(args[1:], as_json)
    mail_only = MAIL_ONLY in args
    rest = []
    for arg in args:
        if arg != MAIL_ONLY:
            rest.append(arg)
    args = rest
    if len(args) > 1 or args[:1] == ["off"]:
        raise _commands().UsageError(USAGE)
    if not sys.stdin.isatty():
        print("This needs a terminal, and a browser on this Mac.", file=sys.stderr)
        return 1
    given = args[0] if args else None
    if given is None or given == "add":
        if given == "add":
            print(ADD_STEPS, file=sys.stderr)
        print(STEPS, file=sys.stderr)
        if mail_only:
            print(MAIL_ONLY_NOTE, file=sys.stderr)
        given = _ask_file()
        if given is None:
            print("Nothing was changed.", file=sys.stderr)
            return 1
    try:
        google_client, file, was_mail_only = _find_client(given)
        mail_only = mail_only or was_mail_only
        sign_in = google.SignIn(google_client, mail_only)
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
    what = "mail headers" if mail_only else "calendar and mail headers"
    print(f"Signed in. Reading your {what}...", file=sys.stderr)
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


def _find_client(given: str) -> tuple[dict, Path | None, bool]:
    """Return the Google client in a file, or that of an account connected before.

    The last value says whether that account was connected for its mail only.
    """
    if "@" in given and "/" not in given:
        text = keychain.load(secret_name(given.lower()))
        if text is None:
            raise google.GoogleError(f"{given} was not connected before. Run: retep connect google")
        kept = unpack(text)
        return kept["client"], None, bool(kept.get("mail_only"))
    file = Path(given).expanduser().absolute()
    return google.read_client(file), file, False


def _disconnect(args: list[str], as_json: bool) -> int:
    daemon_client = client.Client()
    if args:
        address = args[0]
    else:
        accounts = daemon_client.get("/google")["accounts"]
        if not accounts:
            print("Google is not connected, so nothing was changed.")
            return 0
        if len(accounts) != 1:
            print("Say which account: retep connect google off <address>", file=sys.stderr)
            return 2
        address = accounts[0]["account"]
    answer = daemon_client.post("/google/off", {"account": address}, timeout=GOOGLE_TIMEOUT)
    if as_json:
        _commands()._print_json(answer)
        return 0
    print(f"{clean(address)} is not connected any more, and its sign-in is gone from this Mac.")
    todocommands.say_if_sent(daemon_client.get("/todos/settings"), "mail")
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
    """calendar [day | week | all | <id> | --refresh]: recap what is coming up, or show one event."""
    views = {"day": render_day, "week": render_week, "all": render_calendar}
    if len(args) == 1 and args[0] in views:
        return _show([], as_json, CALENDAR_USAGE, "calendar", "events", views[args[0]])
    if len(args) == 1 and not args[0].startswith("-"):
        return _open("event", args[0], as_json, render_event)
    return _show(args, as_json, CALENDAR_USAGE, "calendar", "events", render_recap)


def run_mail(args: list[str], as_json: bool) -> int:
    """mail [<id> | --all | --refresh]: sum up unread mail of every inbox, or open one message."""
    if args == ["--all"]:
        return _show([], as_json, MAIL_USAGE, "mail", "mail", render_all_mail)
    if len(args) == 1 and not args[0].startswith("-"):
        return _open("mail", args[0], as_json, render_message)
    return _show(args, as_json, MAIL_USAGE, "mail", "mail", render_mail)


def _show(args: list[str], as_json: bool, usage: str, name: str, key: str, render) -> int:
    if args not in ([], ["--refresh"]):
        raise _commands().UsageError(usage)
    # Always asked anew: an event added a moment ago must show.
    _commands().tell_waiting("Asking Google…")
    answer = fresh_google(GOOGLE_TIMEOUT)
    if as_json:
        _commands()._print_json({key: answer[key], "accounts": answer["accounts"]})
        return 0
    if not answer["accounts"]:
        print_accounts(answer)
        return 1
    now = time.time()
    lines = _footer(answer, now)
    if answer[key]:
        lines.append(Text(f"To open one: retep {name} <id>", style="dim"))
    Console().print(Group(render(answer, now), *lines))
    return 0


def fresh_google(timeout: float) -> dict:
    """Return what GET /google does, after asking Google. If that takes too long, what was known."""
    daemon = client.Client()
    try:
        return daemon.post("/google/refresh", timeout=timeout)
    except client.NoAnswer:
        answer = daemon.get("/google")
        if not answer["accounts"]:
            raise
        for account in answer["accounts"]:
            account["error"] = account["error"] or "Google is slow to answer. This is from earlier."
        return answer


def _open(kind: str, ref: str, as_json: bool, render) -> int:
    path = f"/google/{kind}/{quote(ref, safe='')}"
    answer = client.Client().get(path, timeout=client.OPEN_TIMEOUT)
    if as_json:
        _commands()._print_json(answer)
        return 0
    Console().print(render(answer, time.time()))
    if kind == "mail":
        print(f"To-dos from it: retep harvest mail {clean(ref)}")
    return 0


def render_message(message: dict, now: float) -> Group:
    """Lay out one opened message."""
    parts = [Text(""), Text(clean(message["subject"]), style="bold")]
    rows = [("From", clean(message["from"])), ("To", first_line(message["to"], 200))]
    rows.append(("When", f"{_day(message['at'])} {_clock(message['at'])} · {age(message['at'], now)}"))
    if message["files"]:
        names = []
        for name in message["files"]:
            names.append(clean(name))
        rows.append(("Files", ", ".join(names)))
    parts.append(grid(rows))
    parts.append(Text(""))
    parts.append(Text(plaintext.tidy(message["text"]) or "It has no text that Retep can show."))
    link = f"https://mail.google.com/mail/?authuser={quote(message['account'])}#all/{quote(message['id'])}"
    parts.append(Text("\nIn Gmail: " + link, style="dim"))
    return Group(*parts)


def render_event(event: dict, now: float) -> Group:
    """Lay out one event with its description and guests."""
    parts = [Text(""), Text(clean(event["title"]), style="bold")]
    if event["all_day"]:
        # The end is the day after the last one.
        last = event["end"] - 3600
        when = _day(event["start"])
        if _day(last) != when:
            when += f" to {_day(last)}"
        when += ", all day"
    else:
        when = f"{_day(event['start'])} {_clock(event['start'])}"
        if event["end"] - event["start"] < DAY:
            when += f"–{_clock(event['end'])}"
        else:
            when += f" to {_day(event['end'])} {_clock(event['end'])}"
    rows = [("When", when)]
    if event["place"].strip():
        rows.append(("Where", clean(event["place"])))
    if event["link"]:
        rows.append(("Meeting", clean(event["link"])))
    rows.append(("Calendar", clean(event["calendar"])))
    guests = []
    for guest in event["guests"]:
        answer = ANSWERS.get(guest["answer"], "no answer yet")
        guests.append(f"{clean(guest['name'])} ({answer})")
    if guests:
        rows.append(("Guests", ", ".join(guests)))
    parts.append(grid(rows))
    text = plaintext.tidy(event["text"])
    if text:
        parts.append(Text("\n" + text))
    return Group(*parts)


def _day(at: float) -> str:
    day = time.localtime(at)
    return f"{time.strftime('%A', day)}, {day.tm_mday} {time.strftime('%b', day)}"


def _clock(at: float) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def _coming(answer: dict, now: float, until: float) -> list[dict]:
    """Return the events that are on between now and then, in order."""

    def begin(event: dict) -> tuple[float, bool]:
        return event["start"], not event["all_day"]

    events = []
    for event in sorted(answer["events"], key=begin):
        if event["end"] > now and event["start"] < until:
            events.append(event)
    return events


def _add_days(parts: list, events: list[dict], now: float) -> None:
    days = {}
    for event in events:
        # What has begun counts as today's.
        days.setdefault(_day(max(event["start"], now)), []).append(event)
    for title, on_day in days.items():
        add_section(parts, title.upper(), grid(event_rows(on_day, now, with_day=False)))


def _sum_up(events: list[dict], now: float, until: float) -> str:
    """Say how many events there are, how long they take, and which day has most."""
    timed = 0
    per_day = {}
    spans = []
    for event in events:
        day = _day(max(event["start"], now))
        per_day[day] = per_day.get(day, 0) + 1
        if not event["all_day"]:
            timed += 1
            spans.append((max(event["start"], now), min(event["end"], until)))
    text = f"{len(events)} event{'' if len(events) == 1 else 's'}"
    if timed:
        text += f" · {_hours(_covered(spans))} booked"
    if len(per_day) > 1:
        busiest = max(per_day, key=per_day.get)
        if per_day[busiest] > 1:
            text += f" · busiest: {busiest} ({per_day[busiest]})"
    return text


def _covered(spans: list[tuple[float, float]]) -> float:
    """Return how many seconds the spans take, counting what overlaps once."""
    total = 0.0
    reached = 0.0
    for start, end in sorted(spans):
        start = max(start, reached)
        if end > start:
            total += end - start
            reached = end
    return total


def _hours(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def render_day(answer: dict, now: float) -> Group:
    """Lay out the next 24 hours."""
    until = now + DAY
    events = _coming(answer, now, until)
    if not events:
        return Group(Text("\nNothing in the next 24 hours."))
    parts = [Text("\nNext 24 hours: " + _sum_up(events, now, until), style="bold")]
    _add_days(parts, events, now)
    return Group(*parts)


def render_week(answer: dict, now: float) -> Group:
    """Lay out the next seven days."""
    until = now + WEEK
    events = _coming(answer, now, until)
    if not events:
        return Group(Text("\nNothing in the next 7 days."))
    parts = [Text("\nNext 7 days: " + _sum_up(events, now, until), style="bold")]
    _add_days(parts, events, now)
    return Group(*parts)


def render_recap(answer: dict, now: float) -> Group:
    """Lay out the day, then a line about the week and what the day does not show of it."""
    week = _coming(answer, now, now + WEEK)
    rest = []
    for event in week:
        if event["start"] >= now + DAY:
            rest.append(event)
    parts = [render_day(answer, now)]
    if rest:
        parts.append(Text("\nNext 7 days: " + _sum_up(week, now, now + WEEK), style="bold"))
        _add_days(parts, rest, now)
    else:
        parts.append(Text("\nNothing else in the next 7 days."))
    return Group(*parts)


def render_calendar(answer: dict, now: float) -> Group:
    """Lay out all that is known of the coming days, with a section for each day."""
    parts = []
    _add_days(parts, _coming(answer, now, float("inf")), now)
    if not parts:
        parts.append(Text(f"Nothing in the next {google.DAYS_AHEAD} days."))
    return Group(*parts)


def render_mail(answer: dict, now: float) -> Group:
    """Sum up every inbox: what is in Primary, important first, and how much was left out."""
    several = len(answer["accounts"]) > 1
    shown = _with_short_inboxes(primary(answer["mail"]), answer["accounts"])
    important = []
    other = []
    for mail in shown:
        if mail["important"]:
            important.append(mail)
        else:
            other.append(mail)
    title = f"\n{len(shown)} unread in Primary"
    if several:
        title += f", across {len(answer['accounts'])} inboxes"
    parts = [Text(title, style="bold")]
    if several:
        rows = []
        for account in answer["accounts"]:
            in_all = 0
            in_important = 0
            for mail in shown:
                if mail["inbox"] == account["account"]:
                    in_all += 1
                    in_important += mail["important"]
            rows.append((clean(account["account"]), f"{in_all} unread, {in_important} important"))
        parts.append(grid(rows))
    if important:
        add_section(parts, f"IMPORTANT ({len(important)})", grid(mail_rows(important, now, several)))
    if other:
        add_section(parts, f"OTHER ({len(other)})", grid(mail_rows(other, now, several)))
    if answer["course_mail"]:
        title = "FROM GRADESCOPE AND PENSIEVE, LAST 30 DAYS"
        add_section(parts, title, grid(mail_rows(answer["course_mail"], now)))
    left_out = _left_out(answer["mail"])
    if left_out:
        counts = []
        for group, mails in left_out.items():
            counts.append(f"{len(mails)} {group}")
        parts.append(Text(f"\nLeft out: {', '.join(counts)}. See them: retep mail --all", style="dim"))
    for account in answer["accounts"]:
        if account.get("capped"):
            text = f"\nOnly the newest {google.MAX_UNREAD} unread messages of {clean(account['account'])} are counted."
            parts.append(Text(text, style="dim"))
    return Group(*parts)


def render_all_mail(answer: dict, now: float) -> Group:
    """Lay out unread mail with what render_mail leaves out."""
    several = len(answer["accounts"]) > 1
    parts = [render_mail({**answer, "mail": primary(answer["mail"])}, now)]
    for group, mails in _left_out(answer["mail"]).items():
        mails = _with_short_inboxes(mails, answer["accounts"])
        add_section(parts, f"{group.upper()} ({len(mails)})", grid(mail_rows(mails, now, several)))
    return Group(*parts)


def _with_short_inboxes(mails: list[dict], accounts: list[dict]) -> list[dict]:
    """Return the mails with the inbox's name before the "@", if that tells the inboxes apart.

    A whole address leaves no room for the subject. It stays in "inbox".
    """
    names = set()
    for account in accounts:
        names.add(account["account"].partition("@")[0])
    found = []
    for mail in mails:
        address = mail["account"]
        short = address.partition("@")[0] if len(names) == len(accounts) else address
        found.append({**mail, "account": short, "inbox": address})
    return found


def _left_out(mails: list[dict]) -> dict[str, list[dict]]:
    groups = {}
    for mail in mails:
        group = mail.get("group", google.PRIMARY)
        if group != google.PRIMARY:
            groups.setdefault(group, []).append(mail)
    return groups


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
