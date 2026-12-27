"""The next seven days, day by day: events, what is due, and the time between events.

It asks the sources that `today` asks, and shows what is due by the same rules. How long work
takes is not guessed. What is not known of the calendar is said first, because a day without
events is only free if the calendar was read.
"""

import re
import time
from datetime import date, datetime, timedelta

from rich.console import Console, Group
from rich.text import Text

from retep import commands, googlecommands, today
from retep.render import (
    DAY, MAX_DUE, STALE_SECONDS, add_section, age, clean, due_words, event_rows, first_line, grid, next_day,
)

SOURCES = ("google", "canvas")
DAYS_SHOWN = 7
# Free time is looked for between these hours, and shown from this length on.
FROM_HOUR = 9
TO_HOUR = 21
FREE_SECONDS = 3600
FREE_NOTE = (
    f"Free is an hour or more without an event, between {FROM_HOUR:02}:00 and {TO_HOUR}:00."
    " All-day events do not count as busy."
)


def lay_out(found: dict, problems: dict, now: float) -> dict:
    """Sort what the sources say into days. found and problems are what today.read returns.

    Returns {"notices": [str], "late", "days", "after"}. late and after are items of
    render.due_items: due before today, and within a week but after the last day. A day is
    {"date", "events", "still_on", "due", "free"}: an event is in the day it starts, and in
    still_on of later days. One that is also a to-do has that in "also_due", and the to-do is
    not in due. free has pairs of times, or is None if the calendar is not known well enough.
    """
    notices, is_known = calendar_notices(found.get("google"), problems, now)
    for name in ("canvas", "todos"):
        if name in problems:
            what = {"canvas": "Canvas", "todos": "your to-do list"}[name]
            notices.append(f"Problem with {what}, so something due may be missing: {problems[name]}")
    # A day more than is shown, because the clock may change within the week.
    events = next_day(found.get("google", {}).get("events", []), now, (DAYS_SHOWN + 1) * DAY)
    due = today.pick(found, now)["due_this_week"]
    first = date.fromtimestamp(now)
    days = []
    for number in range(DAYS_SHOWN):
        day = first + timedelta(days=number)
        on_day = []
        still_on = []
        for event in events:
            begins = date.fromtimestamp(max(event["start"], now))
            if begins == day:
                on_day.append(event)
            elif begins < day and event["end"] > (_at(day, 0) if event["all_day"] else _at(day, FROM_HOUR)):
                still_on.append(event)
        due_on_day = []
        for item in due:
            if date.fromtimestamp(item["due"]) == day:
                due_on_day.append(item)
        on_day, due_on_day = _each_once(on_day, due_on_day)
        free = _free(events, max(now, _at(day, FROM_HOUR)), _at(day, TO_HOUR)) if is_known else None
        days.append({"date": day.isoformat(), "events": on_day, "still_on": still_on, "due": due_on_day, "free": free})
    late = []
    after = []
    for item in due:
        if item["due"] < _at(first, 0):
            late.append(item)
        elif item["due"] >= _at(first + timedelta(days=DAYS_SHOWN), 0):
            after.append(item)
    return {"notices": notices, "late": late, "days": days, "after": after}


def calendar_notices(answer: dict | None, problems: dict, now: float) -> tuple[list[str], bool]:
    """Say what is missing or old in the calendars, and whether free time can be told from them."""
    if answer is None:
        reason = problems.get("google", "Google did not answer.")
        return [f"Your calendar could not be read, so events and free time are missing: {reason}"], False
    accounts = []
    for account in answer["accounts"]:
        if not account.get("mail_only"):
            accounts.append(account)
    if not accounts:
        text = "No calendar is connected, so events and free time are missing."
        if answer.get("error"):
            return [f"{text} {answer['error']}"], False
        return [text + " To connect one: retep connect google"], False
    with_events = set()
    for event in answer["events"]:
        with_events.add(event.get("account"))
    notices = []
    is_known = True
    for account in accounts:
        name = account["account"]
        read_at = account["read_at"]
        error = account["error"] or answer.get("error")
        reason = f": {error}" if error else "."
        if read_at is None and name not in with_events:
            notices.append(f"The calendar of {name} could not be read, so its events and your free time are missing{reason}")
            is_known = False
        elif read_at is None:
            notices.append(f"The calendar of {name} may be out of date{reason}")
        elif error or now - read_at > STALE_SECONDS:
            notices.append(f"The calendar of {name} was last read {age(read_at, now)}, and may have changed{reason}")
            # So old, it says too little of the days ahead.
            is_known = is_known and now - read_at < DAY
    return notices, is_known


def _at(day: date, hour: int) -> float:
    return datetime(day.year, day.month, day.day, hour).timestamp()


def _each_once(events: list[dict], due: list[dict]) -> tuple[list[dict], list[dict]]:
    """Bring together what is on one day both an event and due, by its name."""
    left = list(due)
    kept = []
    for event in events:
        same = None
        for item in left:
            if same is None and _same_name(event["title"], item["title"]):
                same = item
        length = event["end"] - event["start"]
        if same is not None and (length == 0 or (event["all_day"] and length < 1.5 * DAY)):
            continue  # It only marks the deadline, as those of a Canvas calendar do.
        if same is not None:
            left.remove(same)
        kept.append({**event, "also_due": same})
    return kept, left


def _same_name(event_title: str, due_title: str) -> bool:
    """Compare the words. Canvas work ends in its course, which an event may leave out."""
    words = _words(event_title)
    without_course = re.sub(r"\s*\([^()]*\)\s*$", "", due_title)
    return bool(words) and words in (_words(due_title), _words(without_course))


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def _free(events: list[dict], start: float, end: float) -> list[tuple[float, float]]:
    """Return the stretches between start and end in which no event is on."""

    def begin(event: dict) -> float:
        return event["start"]

    stretches = []
    reached = start
    for event in sorted(events, key=begin):
        if event["all_day"]:
            continue
        until = min(event["start"], end)
        if until - reached >= FREE_SECONDS:
            stretches.append((reached, until))
        reached = max(reached, event["end"])
    if end - reached >= FREE_SECONDS:
        stretches.append((reached, end))
    return stretches


def render_week(week: dict, now: float) -> Group:
    """Lay out the days, with what is not known above them."""
    parts = [Text("\nThe next seven days", style="bold")]
    for notice in week["notices"]:
        parts.append(Text("\n" + clean(notice), style="yellow"))
    if week["late"]:
        rows = []
        for item in week["late"][:MAX_DUE]:
            rows.append((item["when"], _due_text(item)))
        add_section(parts, "LATE", grid(rows))
        if len(week["late"]) > MAX_DUE:
            parts.append(Text(f"  and {len(week['late']) - MAX_DUE} more: retep todo", style="dim"))
    names = {0: "TODAY, ", 1: "TOMORROW, "}
    knows_free = False
    for number, day in enumerate(week["days"]):
        title = googlecommands._day(_at(date.fromisoformat(day["date"]), 12)).upper()
        add_section(parts, names.get(number, "") + title, grid(_day_rows(day, now, not week["notices"])))
        knows_free = knows_free or day["free"] is not None
    if week["after"]:
        rows = []
        for item in week["after"]:
            rows.append((item["when"], _due_text(item)))
        add_section(parts, "JUST AFTER", grid(rows))
    if knows_free:
        parts.append(Text("\n" + FREE_NOTE, style="dim"))
    return Group(*parts)


def _day_rows(day: dict, now: float, is_sure: bool) -> list[tuple[str, str]]:
    """Return when and what for one day: whole days first, the rest by the clock, then free time."""
    timed = []
    rows = []
    for event in day["still_on"]:
        rows.append(("still on", first_line(event["title"], 80)))
    for event in day["events"]:
        _, when, text = event_rows([event], now, with_day=False)[0]
        if event["start"] == event["end"]:
            when = googlecommands._clock(event["start"])
        # The end of a whole day is the day after the last one.
        last = event["end"] - DAY / 2
        if event["all_day"] and date.fromtimestamp(last).isoformat() > day["date"]:
            text += f" · until {googlecommands._day(last)}"
        if event["also_due"] is not None:
            clock = _due_clock(event["also_due"], now)
            text += " · due " + (clock or "this day") + _notes(event["also_due"])
        if event["all_day"]:
            rows.append((when, text))
        else:
            timed.append((event["start"], when, text))
    for item in day["due"]:
        clock = _due_clock(item, now)
        when = "was due " if clock and item["due"] < now else "due "
        timed.append((item["due"], (when + clock).strip(), _due_text(item)))
    for _, when, text in sorted(timed):
        rows.append((when, text))
    if not rows:
        rows.append(("", "Nothing planned" if is_sure else "Nothing that Retep knows of"))
    if day["free"]:
        stretches = []
        for start, end in day["free"]:
            stretches.append(f"{googlecommands._clock(start)}–{googlecommands._clock(end)}")
        rows.append(("free", ", ".join(stretches)))
    return rows


def _due_clock(item: dict, now: float) -> str:
    """Return the time of day an item is due, or "" if only its day is known."""
    return item["when"].removeprefix(due_words(item["due"], now)).strip()


def _due_text(item: dict) -> str:
    return first_line(item["title"], 80) + _notes(item)


def _notes(item: dict) -> str:
    notes = list(item["notes"])
    if item["id"] is not None:
        notes.append(f"to-do {item['id']}")
    text = ""
    for note in notes:
        text += " · " + note
    return text


def run_week(args: list[str], as_json: bool) -> int:
    """week: show the next seven days, day by day."""
    if args:
        raise commands.UsageError("week [--json]")
    commands.tell_waiting("Looking at your calendar, courses and to-dos…")
    found, problems = today.read(SOURCES)
    now = time.time()
    week = lay_out(found, problems, now)
    if as_json:
        commands._print_json(week)
    else:
        Console().print(render_week(week, now))
    return 0
