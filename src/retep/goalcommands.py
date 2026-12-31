"""The command goals: habits, counts, measures and resolutions, and how they stand."""

import difflib
import re
import select
import sys
import time
from datetime import date, timedelta

from rich.cells import cell_len
from rich.console import Console, Group
from rich.table import Table
from rich.text import Text

from retep import client, goalreading, goals, goalwords, jobcommands, plainwords, todo
from retep.goalstore import BACK_DAYS, check_day
from retep.render import clean, first_line, grid

USAGES = {
    "all": "goals [all | <goal>] [--json]",
    "add": "goals add <words> [--json]",
    "done": "goals done <goal> [<step> | <number> | all] [<day>] [--json]",
    "log": "goals log <goal> <number> [<day>] [--json]",
    "step": "goals step <goal> <words> [--json]",
    "edit": "goals edit <goal> <words> [--json]",
    "drop": "goals drop <goal> [--json]",
    "open": "goals open <goal> [--json]",
    "undo": "goals undo [--json]",
}
VERBS = list(USAGES)
MAX_LENGTH = 60_000  # characters of a text that the daemon takes
GREEN = "#6b9e5b"
BAR = 12
BAR_FROM = 60  # columns that a bar needs
TITLE = 19  # columns for titles below Progress and Resolutions, where there is room
SHORT_TITLE = 14  # columns that a title keeps beside squares
SHORT_TEXT = 16  # and what then says how it stands: "3 of 4 this week"
LONG_PART = 24  # columns: a longer part, such as a step's name, may wrap within itself
DATE_AT = 41  # the column of the date
WEEKS = 8
ENTRIES = 10
TODAY_LINES = 3  # goals that today names
SECTIONS = (("Habits", ("habit",)), ("Progress", ("count", "measure")), ("Resolutions", ("steps",)))
WELL_DONE = "You did it!"
START = """No goals yet. Say one in your own words:
  goals add Swim 3x a week
  goals add Read 20 books by end of year
Or paste a whole list, one goal per line, after: goals add"""


class _Left(Exception):
    """The person was asked something, and left it."""


def run_goals(args: list[str], as_json: bool) -> int:
    """goals: show how they stand, or change one."""
    daemon = client.Client()
    verb = args[0] if args else "all"
    rest = args[1:]
    can_ask = jobcommands._has_terminal() and not as_json
    try:
        if verb == "add":
            return _add(daemon, " ".join(rest), as_json, can_ask)
        if verb == "all" and not rest:
            return _list(daemon, bool(args), as_json)
        if verb == "undo" and not rest:
            return _undo(daemon, as_json)
        if verb in VERBS:
            if verb in ("all", "undo") or not " ".join(rest).strip():
                raise jobcommands._usage(USAGES[verb])
            if verb == "open":
                return _open(daemon, " ".join(rest), as_json, can_ask)
            try:
                active = daemon.get("/goals")["goals"]
            except client.RequestFailed:
                # A goal that cannot be read stops the list, but by its number it can be dropped.
                if verb != "drop" or not " ".join(rest).isdecimal():
                    raise
                return _move(daemon, {"id": int(" ".join(rest))}, "dropped", None, as_json)
            if verb in ("done", "log"):
                return _log(daemon, active, verb, " ".join(rest).split(), as_json, can_ask)
            if verb == "drop":
                goal = _choose(goalwords.find(active, rest), " ".join(rest), can_ask)
                return _move(daemon, goal, "dropped", None, as_json)
            return _reword(daemon, active, verb, rest, as_json, can_ask)
        words = " ".join(args).split()
        active = daemon.get("/goals")["goals"]
        if goalwords.find(active, words):
            return _page(daemon, " ".join(args), as_json, can_ask)
        said = _habit_days(active, words)
        if said is not None:
            return _log_days(daemon, *said, as_json)
        if len(words) >= plainwords.FEWEST and not goalwords.find(daemon.get("/goals?all=1")["goals"], words):
            return plainwords.run_request(" ".join(words), "goals", as_json)
        return _page(daemon, " ".join(args), as_json, can_ask)
    except _Left:
        _say("Nothing was changed.")
        return 0
    except (ValueError, client.RequestFailed) as error:
        # Those of the daemon too, which other commands print unbroken, as they may hold a path to copy.
        Console(stderr=True).print(Text(clean(error)))
        return 1


def _say(text: str) -> None:
    """Print a text that breaks between words in a narrow window."""
    Console().print(Text(clean(text)))


# What it says


def _parts(goal: dict) -> list[str]:
    """Return what says how a goal stands, the most telling first."""
    progress = goal["progress"]
    if goal["kind"] == "habit":
        days = int(goal["target"])
        streak = f"{progress['streak']} {progress['streak_unit']} in a row"
        if days == 7 and progress["streak"] > 1:
            parts = [streak]
        else:
            parts = [f"{progress['done_this_week']} of {days} this week"]
            if progress["streak"] > 1:
                parts.append(streak)
        if goal["due"] is not None and goal["due"] < progress["today"]:
            parts.append("the date has passed")
        return parts
    if goal["kind"] == "steps" and not goal["steps"]:
        return [progress["needs"] or "open"]
    if progress["state"] == "unstarted":
        return [f"Where are you now? goals log {goal['id']} <number>"]
    # The title names what is counted, but money reads better with its sign.
    sign = goal["unit"] if goal["unit"] in goals.MONEY_SIGNS else ""
    if goal["kind"] == "measure":
        said = goals.amount_words(progress["value"], goal["unit"])
        if goal["start"] != progress["value"]:
            said += f", from {goals.amount_words(goal['start'], sign)}"
        parts = [said]
    else:
        parts = [f"{goals.amount_words(progress['value'], sign)} of {goals.amount_words(progress['target'], sign)}"]
    if progress["state"] == "behind":
        # After the due day, only that. How much is missing helps nobody any more.
        if not _has_passed(goal):
            parts.append(f"{goals.amount_words(progress['behind'], sign)} behind")
        if progress["needs"]:
            parts.append(progress["needs"] + ("" if _has_passed(goal) else " gets you there"))
    elif progress["state"] == "met":
        parts.append("done" if goal["kind"] == "steps" else "met")
    elif progress["state"] in ("on_pace", "ahead"):
        parts.append(progress["state"].replace("_", " "))
    if progress["next_step"] is not None:
        parts.append("next: " + progress["next_step"])
    return parts


def _has_passed(goal: dict) -> bool:
    is_over = goal["due"] is not None and goal["due"] < goal["progress"]["today"]
    return goal["state"] == "active" and is_over and (goal["kind"] == "habit" or goal["progress"]["state"] == "behind")


def _read(goal: dict, today: date) -> dict:
    """Return a goal of the daemon's with days instead of texts, and today beside its progress."""
    goal = {**goal, "progress": {**goal["progress"], "today": today}}
    goal["due"] = None if goal["due"] is None else date.fromisoformat(goal["due"])
    earlier = []
    for change in goal["earlier_targets"]:
        earlier.append({"until": date.fromisoformat(change["until"]), "target": change["target"]})
    goal["earlier_targets"] = earlier
    return goal


def _stands(goal: dict, met: bool, day: date | None = None) -> str:
    """Say in one line how a goal stands after a change, and once that it is met."""
    today = date.fromtimestamp(time.time())
    goal = _read(goal, today)
    parts = _parts(goal)
    if met and goal["kind"] == "habit":
        progress = goal["progress"]
        # The week it was added has fewer days, and asks for no more.
        is_short = progress["done_this_week"] < goal["target"]
        parts.append("full marks for a short week" if is_short else "that is your week, well done!")
    elif met:
        if parts[-1] in ("met", "done"):
            parts.pop()
        parts.append(WELL_DONE)
    return f"{_on(day)}{_name(goal)}: {clean(' · '.join(parts))}"


def _on(day: date | None) -> str:
    """Name the day of a change first, unless it is today."""
    if day is None or day == date.fromtimestamp(time.time()):
        return ""
    return f"{_short_day(day)} · "


def _name(goal: dict) -> str:
    return first_line(goal["title"], todo.MAX_TITLE)


def _short_day(day: date) -> str:
    return f"{day.strftime('%a')} {day.day} {day.strftime('%b')}"


# The list


def render_goals(answer: dict, now: float, width: int | None = None) -> Group:
    """Lay out a GET /goals answer for a window of so many columns, or for this one."""
    if width is None:
        width = Console().width
    today = date.fromtimestamp(now)
    listed = []
    for goal in answer["goals"]:
        listed.append(_read(goal, today))
    unread = []
    for number in answer.get("unread", []):
        unread.append(Text(f"Goal {number} could not be read, so it is left out.", style="dim"))
    if not listed:
        return Group(Text(START), *unread)
    said = _short_day(today)
    room = min(DATE_AT, width - len(said)) - len("GOALS")
    parts = [Text("GOALS", style="bold").append(" " * max(room, 1) + said, style="not bold dim")]
    number_width = 1
    for goal in listed:
        number_width = max(number_width, len(str(goal["id"])))
    active = []
    for goal in listed:
        if goal["state"] == "active":
            active.append(goal)
    for title, kinds in SECTIONS:
        some = []
        for goal in active:
            if goal["kind"] in kinds:
                some.append(goal)
        if some:
            parts.append(Text(title, style="bold"))
            parts.append(_table(some, kinds[0], width, number_width))
    for title, state in (("Done", "done"), ("Dropped", "dropped")):
        some = []
        for goal in listed:
            if goal["state"] == state:
                some.append(goal)
        if some:
            parts.append(Text(title, style="bold"))
            parts.append(_table(some, state, width, number_width))
    hints = _hints(active)
    if len(active) < len(listed):
        hints.append(("" if hints else "\n") + "Take one up again: goals open <n>")
    for hint in hints:
        parts.append(Text(hint, style="dim"))
    return Group(*parts, *unread)


# What today says of them


def pressing(found: list[dict], now: float) -> list[dict]:
    """Return the goals of a GET /goals answer that today names, the most pressing first.

    Habits that need today, then what is behind, then goals whose day has passed.
    """
    today = date.fromtimestamp(now)
    needed = []
    behind = []
    passed = []
    for goal in found:
        read = _read(goal, today)
        if _is_over(read):
            passed.append(goal)
        elif read["progress"]["needs_today"]:
            needed.append(goal)
        elif read["progress"]["state"] == "behind":
            behind.append(goal)
    return needed + behind + passed


def today_lines(found: list[dict], now: float, width: int) -> tuple[str, list[Text]]:
    """Return what follows the heading, and a line for each of the first goals that pressing returned.

    A line has number, title and what is needed, the title cut to fit a window of so many columns.
    The last line says how many are left out, or the heading does where that line has no room.
    """
    today = date.fromtimestamp(now)
    listed = found[:TODAY_LINES]
    number_width = 1
    longest = 0
    for goal in listed:
        number_width = max(number_width, len(str(goal["id"])))
        longest = max(longest, cell_len(clean(goal["title"])))
    left_out = ""
    heading = ""
    if len(found) > len(listed):
        left_out = f" … and {len(found) - len(listed)} more: goals"
        first = _today_parts(_read(listed[-1], today))[0]
        if width - number_width - 6 - cell_len(left_out) - cell_len(first) < min(longest, SHORT_TITLE // 2):
            left_out, heading = "", left_out
    rows = []
    column = longest
    for place, goal in enumerate(listed):
        ending = left_out if place == len(listed) - 1 else ""
        # The indent, the number, and two spaces on each side of the title.
        room = width - number_width - 6 - cell_len(ending)
        parts = _today_parts(_read(goal, today))
        # A second part goes before a title is cut to a stub.
        while len(parts) > 1 and room - cell_len(" · ".join(parts)) < min(longest, SHORT_TITLE):
            parts.pop()
        needed = " · ".join(parts)
        title_width = max(room - cell_len(needed), min(longest, SHORT_TITLE // 2))
        column = min(column, title_width)
        rows.append((goal, needed, ending, title_width))
    # One column for all, unless that left every title a stub.
    column = max(column, min(longest, SHORT_TITLE))
    lines = []
    for goal, needed, ending, title_width in rows:
        title = Text(clean(goal["title"]))
        title.truncate(min(column, title_width), overflow="ellipsis", pad=True)
        line = Text("  ").append(f"{goal['id']:>{number_width}}", style="cyan").append("  ")
        line.append_text(title).append("  ")
        line.append(needed, style="yellow" if goal["progress"]["state"] == "behind" else "")
        line.append(ending, style="dim")
        lines.append(line)
    return heading, lines


def _is_over(goal: dict) -> bool:
    """Say whether an open goal's day has passed and it was not met."""
    is_past = goal["due"] is not None and goal["due"] < goal["progress"]["today"]
    return is_past and (goal["kind"] == "habit" or goal["progress"]["state"] != "met")


def _today_parts(goal: dict) -> list[str]:
    """Return what is needed, the most telling first."""
    progress = goal["progress"]
    if _is_over(goal):
        return ["date passed"]
    if goal["kind"] == "habit":
        days = int(goal["target"])
        if days < 7:
            return ["needed today", f"{progress['done_this_week']} of {days} this week"]
        if progress["streak"] > 1:
            return ["needed today", f"{progress['streak']} {progress['streak_unit']} in a row"]
        return ["needed today"]
    sign = goal["unit"] if goal["unit"] in goals.MONEY_SIGNS else ""
    return [f"{goals.amount_words(progress['behind'], sign)} behind", progress["needs"]]


def _table(some: list[dict], what: str, width: int, number_width: int) -> Table:
    """Return the rows of one section: number, title, squares or bar, and how it stands.

    Every column gets its width here, so that a long title is cut and no line is too long.
    """
    texts = []
    longest = 0
    longest_text = 0
    longest_part = 0
    for goal in some:
        if what in ("done", "dropped"):
            parts = [_short_day(date.fromtimestamp(goal["finished_at"]))]
        else:
            parts = _parts(goal)
            if goal["kind"] == "steps" and goal["due"] is not None and goal["progress"]["state"] == "open":
                parts.insert(1, f"by {goals.said_day(goal['due'])}")
        texts.append(parts)
        longest = max(longest, cell_len(clean(goal["title"])))
        longest_text = max(longest_text, cell_len(clean(" · ".join(parts))))
        for part in parts:
            longest_part = max(longest_part, min(cell_len(clean(part)), LONG_PART))
    left = number_width + 4
    room = max(width - left - 2, 2)
    marks = 0
    least = max(width // 3, 1)
    if what == "habit" and room - 16 - min(longest, SHORT_TITLE) >= min(longest_text, SHORT_TEXT):
        marks = 16  # seven squares, the spaces between them, and three after them
        least = SHORT_TITLE
    elif what == "count" and width >= BAR_FROM:
        marks = BAR + 2
    room -= marks
    # Before a title is cut, how it stands goes on a second line.
    title_width = min(longest, max(room - longest_part, least))
    if what in ("count", "steps") and room - longest_text >= TITLE:
        title_width = max(title_width, TITLE)
    table = Table.grid()
    table.add_column(width=left, no_wrap=True)
    table.add_column(width=title_width + 2, no_wrap=True)
    if marks:
        table.add_column(width=marks, no_wrap=True)
    text_width = max(room - title_width, 1)
    table.add_column(width=text_width, overflow="fold")
    for goal, parts in zip(some, texts, strict=True):
        title = Text(clean(goal["title"]))
        title.truncate(title_width, overflow="ellipsis")
        row = [Text(f"  {goal['id']:>{number_width}}", style="cyan"), title]
        if marks:
            row.append(_squares(goal["progress"]["week"]) if what == "habit" else _bar(goal["progress"]))
        is_behind = goal["progress"]["state"] == "behind" and goal["state"] == "active"
        row.append(Text(_wrapped(parts, text_width), style="yellow" if is_behind else ""))
        table.add_row(*row)
    return table


def _wrapped(parts: list[str], width: int) -> str:
    """Join the parts, with a new line where the next one has no room."""
    lines = []
    for part in parts:
        said = clean(part)
        if lines and cell_len(lines[-1] + " · " + said) <= width:
            lines[-1] += " · " + said
        else:
            lines.append(said)
    return "\n".join(lines)


def _squares(week: list[bool | None]) -> Text:
    line = Text()
    for number, done in enumerate(week):
        if number:
            line.append(" ")
        if done is None:
            line.append("·", style="dim")
        elif done:
            line.append("■", style=GREEN)
        else:
            line.append("□")
    return line


def _bar(progress: dict) -> Text:
    """Return how far it is. The bar is full only when it is met, and begins with the first bit."""
    fraction = progress["fraction"] or 0
    filled = int(fraction * BAR + 0.5)
    if 0 < fraction < 1:
        filled = min(max(filled, 1), BAR - 1)
    line = Text("━" * filled, style=GREEN)
    line.append("─" * (BAR - filled), style="dim")
    return line


def _hints(active: list[dict]) -> list[str]:
    """Return what to type next, below an empty line."""
    hints = []
    habit = None
    amount = None
    passed = []
    has_steps = False
    is_open = False
    for goal in active:
        if goal["kind"] == "habit":
            habit = habit or goal
        elif goal["kind"] == "steps":
            has_steps = has_steps or bool(goal["steps"])
            is_open = is_open or not goal["steps"]
        elif amount is None or (goal["kind"] == "count" and amount["kind"] == "measure"):
            amount = goal
        if _has_passed(goal):
            passed.append(goal["id"])
    for number in passed:
        hints.append(f"The date of {number} has passed: goals edit {number} <words>, or goals drop {number}")
    # Only until the person has used a step once.
    if is_open and not has_steps:
        hints.append("Break it into steps: goals step <n> <words>")
    examples = []
    if habit is not None:
        examples.append(f"goals done {_short_name(habit, active)}")
    if amount is not None:
        number = "1" if goalwords.is_whole(amount) else "<number>"
        examples.append(f"goals log {_short_name(amount, active)} {number}")
    if examples:
        hints.append("Log: " + ", ".join(examples))
        if habit is not None:
            hints.append(f"Another day: goals done {_short_name(habit, active)} yesterday, or tue and thu")
    elif active:
        hints.append("Done with one: goals done <n>")
    if hints:
        hints[0] = "\n" + hints[0]
    return hints


def _short_name(goal: dict, active: list[dict]) -> str:
    """Return a word that means only this goal, or its number."""
    words = re.findall(r"[^\W\d_]{3,}", clean(goal["title"]).casefold())
    # Of "read 24 books", the books.
    unit = clean(goal["unit"]).casefold().split()
    if unit and unit[-1] in words:
        words.insert(0, unit[-1])
    for word in words:
        if len(goalwords.find(active, [word])) == 1:
            return word
    return str(goal["id"])


def _list(daemon, everything: bool, as_json: bool) -> int:
    answer = daemon.get("/goals?all=1" if everything else "/goals")
    if as_json:
        jobcommands._print_json(answer)
    elif not answer["goals"] and not everything and daemon.get("/goals?all=1")["goals"]:
        _say("No open goals. The finished and dropped ones: goals all. A new one: goals add <words>")
    else:
        console = Console()
        console.print(render_goals(answer, time.time(), console.width))
    return 0


# One goal


def _page(daemon, name: str, as_json: bool, can_ask: bool) -> int:
    """goals <goal>: one goal with its history. A finished one is found too, if no open one fits."""
    every = daemon.get("/goals?all=1")["goals"]
    active = []
    for goal in every:
        if goal["state"] == "active":
            active.append(goal)
    found = goalwords.find(active, name.split()) or goalwords.find(every, name.split())
    if not found:
        close = difflib.get_close_matches(name.split()[0], VERBS, 1)
        hint = f"Did you mean: goals {close[0]}" if close else "See them: goals. To add one: goals add <words>"
        raise ValueError(f'No goal fits "{name}". {hint}')
    goal = _choose(found, name, can_ask)
    answer = daemon.get(f"/goals/{goal['id']}")
    if as_json:
        jobcommands._print_json(answer)
    else:
        Console().print(_render_page(answer["goal"], date.fromtimestamp(time.time())))
    return 0


def _render_page(goal: dict, today: date) -> Group:
    goal = _read(goal, today)
    number = goal["id"]
    parts = [Text(f"{number}  {clean(goal['title'])}", style="bold")]
    about = _parts(goal)
    if goal["state"] != "active":
        about = [f"{goal['state'].capitalize()} {_short_day(date.fromtimestamp(goal['finished_at']))}"]
    elif goal["due"] is not None:
        about.append(("until " if goal["kind"] == "habit" else "by ") + goals.said_day(goal["due"]))
    parts.append(Text("   " + clean(" · ".join(about))))
    table = Table.grid(padding=(0, 2, 0, 0))
    if goal["kind"] == "habit":
        parts.append(Text("\nThe last weeks", style="bold"))
        table.add_row("", "", Text("M T W T F S S", style="dim"), "")
        for monday, week in _weeks(goal, today):
            done = week.count(True)
            # Before it was added, nothing was asked for.
            is_before = done == 0 and monday + timedelta(days=6) < date.fromisoformat(goal["added"])
            said = "" if is_before else f"{done} of {goals.target_in(goal, monday)}"
            table.add_row("", Text(f"{monday.day} {monday.strftime('%b')}"), _squares(week), Text(said))
        next_words = [f"Done today: goals done {number}", f"Another day: goals done {number} yesterday"]
    elif goal["kind"] == "steps":
        if goal["steps"]:
            parts.append(Text("\nSteps", style="bold"))
        for place, step in enumerate(goal["steps"], 1):
            finished = "open"
            if step["done_at"] is not None:
                day = date.fromtimestamp(step["done_at"])
                finished = f"done {day.day} {day.strftime('%b')}"
            table.add_row("", Text(str(place), style="cyan"), Text(clean(step["title"])), Text(finished, style="dim"))
        next_words = [f"Add a step: goals step {number} <words>"]
        if goal["progress"]["next_step"] is not None:
            next_words.insert(0, f"Finish one: goals done {number} <step>")
    else:
        parts.append(Text("\nLogged last", style="bold") if goal["entries"] else Text("\nNothing is logged yet."))
        for entry in goal["entries"][: -ENTRIES - 1 : -1]:
            said = goals.amount_words(entry["value"], clean(goal["unit"]))
            table.add_row("", Text(_short_day(date.fromisoformat(entry["day"]))), Text(said))
        what = "Log where you are now" if goal["kind"] == "measure" else "Log more"
        next_words = [f"{what}: goals log {number} <number>"]
    if table.row_count:
        parts.append(table)
    if goal["kind"] in ("count", "measure") and len(goal["entries"]) > ENTRIES:
        parts.append(Text(f"  and {len(goal['entries']) - ENTRIES} earlier: goals {number} --json", style="dim"))
    if goal["state"] == "active":
        next_words.append(f"Say it anew: goals edit {number} <words>")
        next_words.append(f"Finished with it: goals done {number} all")
        next_words.append(f"Give it up: goals drop {number}")
        for place, words in enumerate(next_words):
            parts.append(Text(("" if place else "\n") + words, style="dim"))
    else:
        parts.append(Text(f"\nTake it up again: goals open {number}", style="dim"))
    return Group(*parts)


def _weeks(goal: dict, today: date) -> list[tuple[date, list[bool | None]]]:
    """Return the last weeks of a habit, the present one last, none from before it began.

    As in goals.progress, a day before it was added is None, unless it was logged.
    """
    days = set()
    added = date.fromisoformat(goal["added"])
    began = added
    for entry in goal["entries"]:
        day = date.fromisoformat(entry["day"])
        days.add(day)
        began = min(began, day)
    monday = today - timedelta(days=today.weekday())
    weeks = []
    for back in range(WEEKS - 1, -1, -1):
        start = monday - timedelta(days=7 * back)
        if start + timedelta(days=6) < began:
            continue
        week = []
        for number in range(7):
            day = start + timedelta(days=number)
            if day in days:
                week.append(True)
            else:
                week.append(False if added <= day <= today else None)
        weeks.append((start, week))
    return weeks


# Changes


def _add(daemon, text: str, as_json: bool, can_ask: bool) -> int:
    """goals add: show how each line was understood, and save them after one yes."""
    if not text.strip():
        if can_ask:
            text = _read_lines()
        elif not jobcommands._has_terminal():
            text = sys.stdin.read()
        if not text.strip():
            if not can_ask:
                raise jobcommands._usage(USAGES["add"])
            _say("Nothing was saved.")
            return 0
    if len(text) > MAX_LENGTH:
        raise ValueError(f"That is too long for one go: {len(text):,} characters. Give at most {MAX_LENGTH:,}.")
    if can_ask:
        text = _agreed(daemon, text)
        if text is None:
            _say("Nothing was saved.")
            return 0
    saved = daemon.post("/goals", {"text": text})["goals"]
    if as_json:
        jobcommands._print_json({"goals": saved})
        return 0
    new = []
    left_out = []
    for goal in saved:
        if _is_new(goal):
            new.append(goal)
        else:
            left_out.append(goal)
    # With a terminal, why they are left out was said when they were shown.
    if not can_ask:
        for goal in left_out:
            _say(_there(goal))
    if not new:
        _say("Nothing new was saved.")
        return 0
    if can_ask:
        said = "Saved" if len(saved) == 1 else f"Saved {len(new)}"
        if left_out:
            names = []
            for goal in left_out:
                names.append(clean(goal["title"]))
            said += f", left out {len(left_out)}: {', '.join(names)}"
        _say(f"{said}. See how you stand: goals")
        return 0
    _say(f"Saved {len(new)}:")
    rows = []
    for goal in new:
        rows.append((str(goal["id"]), clean(goal["understood"])))
    _print_numbered(rows)
    _say(f"Not right? goals edit {new[-1]['id']} <words>, or goals drop {new[-1]['id']}")
    return 0


def _print_numbered(rows: list[tuple[str, str]]) -> None:
    Console().print(grid(rows))


def _is_new(goal: dict) -> bool:
    return goal["already"] is None and goal["repeats"] is None


def _there(goal: dict) -> str:
    """Say why a line is left out, and how to change the open goal with its title."""
    if goal["already"] is None:
        return f"the same as line {goal['repeats']}: {clean(goal['title'])}"
    if not goal["differs"]:
        return f"already there: {goal['already']} {clean(goal['title'])}"
    return f"already there: {goal['already']} {clean(goal['understood'])}. To change it: goals edit {goal['already']} <words>"


def _agreed(daemon, text: str) -> str | None:
    """Show how a text is understood until the person agrees. Return its lines, or None."""
    while True:
        found = daemon.post("/goals", {"text": text, "save": False})["goals"]
        lines = []
        rows = []
        new = 0
        for number, goal in enumerate(found, 1):
            lines.append(goal["line"])
            new += _is_new(goal)
            rows.append((str(number), clean(goal["understood"]) if _is_new(goal) else _there(goal)))
        _print_numbered(rows)
        if new == 0:
            question = "Nothing new to save. Enter goes on, a number lets you say that one differently: "
        elif len(found) == 1:
            question = "Enter saves it, n does not, 1 lets you say it differently: "
        elif new == 1:
            question = "Enter saves the new one, n saves none, a number lets you say that one differently: "
        else:
            question = f"Enter saves all {new}, n saves none, a number lets you say that one differently: "
        text = None
        while text is None:
            answer = _ask(question)
            if answer is None or answer.casefold() in ("n", "no", "none", "q", "quit"):
                return None
            if _is_yes(answer):
                return "\n".join(lines)
            if answer.isdecimal() and 1 <= int(answer) <= len(found):
                words = _ask(f"{answer}, in other words (Enter leaves it): ")
                # In the middle of a list, a colon at the end would make it a heading.
                words = (words or "").rstrip(" :")
                if goalreading.lines(words):
                    lines[int(answer) - 1] = words
                text = "\n".join(lines)
            else:
                _say("Not understood.")


def _read_lines() -> str:
    """Ask for goals, one per line, until an empty line."""
    _say("Your goals, one per line, typed or pasted. An empty line ends the list.")
    lines = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        except KeyboardInterrupt:
            print()
            return ""
        if line.strip():
            lines.append(line)
        elif not _more_is_there():
            break
    return "\n".join(lines)


def _more_is_there() -> bool:
    """Say whether more of a paste follows, so that an empty line in it does not end the list."""
    try:
        return bool(select.select([sys.stdin], [], [], 0.1)[0])
    except (OSError, ValueError):
        return False


def _log(daemon, active: list[dict], verb: str, words: list[str], as_json: bool, can_ask: bool) -> int:
    """goals done and goals log: a day, a number, a step, or all of a goal."""
    today = date.fromtimestamp(time.time())
    name = " ".join(words)
    typed = words
    day = None
    said = _habit_days(active, words)
    # One day at the end is read below, where it may also be part of an amount.
    if said is not None and (len(said[1]) > 1 or goalwords.split_day(words, today)[1] is None):
        return _log_days(daemon, *said, as_json)
    if not _is_title(active, name):
        left, day = goalwords.split_day(words, today)
        # "monday" may also be a word of the title.
        if day is not None and (goalwords.split_amount(active, left, verb == "log")[0] or not goalwords.find(active, words)):
            words = left
        else:
            day = None
    if verb == "done" and len(words) > 1 and words[-1].casefold() == "all" and not goalwords.find(active, words):
        return _move(daemon, _choose(goalwords.find(active, words[:-1]), name, can_ask), "done", day, as_json)
    found, amount = goalwords.split_amount(active, words, verb == "log")
    if verb == "log":
        # Only these take a number.
        found = _without_steps(found) or found
    elif not found:
        found, amount = _by_step(active, words)
    if not found:
        # What follows a goal's name, and is nothing that is known, was most likely meant as a day.
        named, rest = goalwords.split_name(active, words)
        if named:
            raise ValueError(f'"{" ".join(rest)}" is neither an amount nor a day. {goalwords.DAYS}')
    if amount:
        found = _in_that_unit(found, amount)
    goal = _choose(found, name, can_ask)
    number = goal["id"]
    if day is not None and goal["kind"] != "habit" and not amount:
        amount, day = _which_day(goal, typed, day, today)
    if goal["kind"] != "steps" and amount:
        # A fraction may have been taken for a day: "74 1/2".
        _refuse_fraction(goal, typed if amount[-1] == typed[-2] else amount)
    if goal["kind"] == "steps":
        if verb == "log":
            raise ValueError(f"This goal has no number to log. Finish a step of it: goals done {number} <step>")
        return _finish(daemon, goal, amount, day, as_json, can_ask)
    if goal["kind"] == "habit":
        # A day counts once, however long the swim was. Anything else may be a day that was meant.
        if amount and not goalwords.says_how_much(amount):
            raise ValueError(f'"{" ".join(amount)}" is no day. {goalwords.DAYS}')
        value = 1
    elif amount:
        value = _amount_of(goal, amount)
    elif verb == "done" and goalwords.is_whole(goal):
        value = 1
    else:
        value = _ask_amount(goal, day, can_ask)
    answer = daemon.post(f"/goals/{number}/log", {"value": value, "day": (day or today).isoformat()})
    if as_json:
        jobcommands._print_json(answer)
    else:
        _say_logged(answer, day or today)
    return 0


def _habit_days(active: list[dict], words: list[str]) -> tuple[dict, list[date]] | None:
    """Return the one habit and the days that "gym tue and thu" or "yesterday gym" name, or None.

    A day that is also a word of a title is part of the name.
    """
    today = date.fromtimestamp(time.time())
    if goalwords.find(active, words):
        return None
    rest, day = goalwords.split_day(words, today)
    days = [day]
    found = [] if day is None else goalwords.find(active, rest)
    if not found:
        rest, days = goalwords.split_days(words, today)
        found = goalwords.find(active, rest) if days else []
    if len(found) != 1 or found[0]["kind"] != "habit":
        return None
    return found[0], days


def _log_days(daemon, goal: dict, days: list[date], as_json: bool) -> int:
    """Log days of a habit: all of them, or none if one cannot be logged."""
    for day in days:
        check_day(day, time.time())
    answers = []
    for day in days:
        answers.append(daemon.post(f"/goals/{goal['id']}/log", {"value": 1, "day": day.isoformat()}))
    if as_json:
        jobcommands._print_json(answers[0] if len(answers) == 1 else {"logged": answers})
        return 0
    for day, answer in zip(days, answers, strict=True):
        _say_logged(answer, day)
    return 0


def _say_logged(answer: dict, day: date) -> None:
    if answer["entry"] is None:
        _say(f"{_short_day(day)} is logged already. {_stands(answer['goal'], False)}")
        return
    _say(_stands(answer["goal"], answer["met"], day))
    for also in answer["also"]:
        _say(f"That counts as cardio too. {_stands(also, False, day)}")


def _which_day(goal: dict, typed: list[str], day: date, today: date) -> tuple[list[str], date]:
    """Decide what "31 dec 26" means: that day, or 31 on the 26th. Returns the amount, which may be none, and the day.

    What cannot be logged is not meant. Raises ValueError if both can be.
    """
    other = goalwords.other_day(typed, today)
    if other is None:
        return [], day
    amount, other_day = other
    earliest = today - timedelta(days=BACK_DAYS)
    if not earliest <= other_day <= today or (goal["kind"] == "steps" and int(amount) > len(goal["steps"])):
        return [], day
    if earliest <= day <= today:
        whole = f"{day.strftime('%b').casefold()} {day.day} {day.year}"
        raise ValueError(
            f'"{" ".join(typed[-3:])}" can be a day, or {amount} and a day. Write {whole}, or {amount} {goalwords.spelled(other_day)}.'
        )
    return [amount], other_day


def _refuse_fraction(goal: dict, words: list[str]) -> None:
    """Raise ValueError if "74 1/2" is among the words."""
    found = goalwords.fraction(words)
    if found is None:
        return
    amount, value, (month, day) = found
    said = goalwords.spelled(date(2000, month, day))
    if goal["kind"] == "habit":
        raise ValueError(f"Is {month}/{day} a day? Then write: goals done {goal['id']} {said}")
    command = f"goals log {goal['id']} {amount} {said}"
    if goalwords.is_whole(goal):
        raise ValueError(f"Is {month}/{day} a day? Then write: {command}")
    raise ValueError(f"Is that {round(value, 3):.12g}, or {amount} and a day? Write the number so, or: {command}")


def _amount_of(goal: dict, words: list[str]) -> float:
    _refuse_fraction(goal, words)
    is_saved = goal["kind"] == "count" and not goal["unit"] and goal["title"].split()[0].casefold() in goalreading.SAVING
    value = goalwords.read_amount(words, goal["unit"], is_saved)
    if value is None:
        raise ValueError(f'"{" ".join(words)}" is neither a number nor a day. {goalwords.DAYS}')
    if goalwords.is_whole(goal) and value != int(value):
        # Such as 30.12, which may be a day.
        raise ValueError(f"This goal counts whole {goal['unit']}. {goalwords.DAYS}")
    return value


def _is_title(active: list[dict], name: str) -> bool:
    for goal in active:
        if todo.key_of(goal["title"]) == todo.key_of(name):
            return True
    return False


def _without_steps(found: list[dict]) -> list[dict]:
    kept = []
    for goal in found:
        if goal["kind"] != "steps":
            kept.append(goal)
    return kept


def _in_that_unit(found: list[dict], amount: list[str]) -> list[dict]:
    """Of several goals, keep those that an amount can be meant for."""
    if len(found) < 2:
        return found
    kept = []
    for goal in found:
        try:
            if goal["kind"] in ("habit", "steps") or goalwords.read_amount(amount, goal["unit"]) is not None:
                kept.append(goal)
        except ValueError:
            continue
    return kept or found


def _by_step(active: list[dict], words: list[str]) -> tuple[list[dict], list[str]]:
    """Return the goals of which the words name a step, with or without the goal, and the step's words."""
    with_steps = []
    for goal in active:
        if goal["kind"] == "steps":
            with_steps.append(goal)
    found, rest = goalwords.split_name(with_steps, words)
    if found:
        fitting = []
        for goal in found:
            if goalreading.find(goal["steps"], " ".join(rest)):
                fitting.append(goal)
        return fitting or found, rest
    for goal in with_steps:
        if goalreading.find(_open_steps(goal), " ".join(words)) and not words[0].isdecimal():
            found.append(goal)
    return found, words


def _open_steps(goal: dict) -> list[dict]:
    left = []
    for step in goal["steps"]:
        if step["done_at"] is None:
            left.append(step)
    return left


def _finish(daemon, goal: dict, words: list[str], day: date | None, as_json: bool, can_ask: bool) -> int:
    """Finish a step of a goal, or the goal if no step of it is left."""
    name = " ".join(words)
    left = _open_steps(goal)
    number = goal["id"]
    if not name:
        if not left:
            return _move(daemon, goal, "done", day, as_json)
        if can_ask:
            _say(f"{_name(goal)}:")
            _print_steps(goal)
            name = _ask("Which step is done? A number, all for the whole goal, or Enter to leave it: ")
            if not name:
                raise _Left
            if name.casefold() == "all":
                return _move(daemon, goal, "done", day, as_json)
        else:
            titles = []
            for step in left:
                titles.append(step["title"])
            raise ValueError(f"Which step? goals done {number} <step>, with one of: {', '.join(titles)}. For the whole goal: goals done {number} all")
    # A step is shown by its place in the goal.
    steps = []
    for place, step in enumerate(goal["steps"], 1):
        steps.append({**step, "id": place, "step_id": step["id"]})
    found = goalreading.find(steps, name)
    if len(found) > 1:
        still_open = []
        for step in found:
            if step["done_at"] is None:
                still_open.append(step)
        found = still_open or found
    if not found and len(words) > 1 and goalreading.find(steps, " ".join(words[:-1])):
        raise ValueError(f'"{words[-1]}" is no day. {goalwords.DAYS}')
    if not found:
        raise ValueError(f'No step fits "{name}". See them: goals {number}. To add it: goals step {number} <words>')
    if len(found) > 1 and found[0]["done_at"] is None:
        numbers = []
        for step in found:
            numbers.append(f"{step['id']} {step['title']}")
        raise ValueError(f"Several steps fit: {', '.join(numbers)}. Say its number: goals done {number} <number>")
    answer = daemon.post(f"/goals/{number}/step", {"done": found[0]["step_id"], "day": None if day is None else day.isoformat()})
    if as_json:
        jobcommands._print_json(answer)
    elif answer["step"] is None:
        _say(f"That step is done already. {_stands(answer['goal'], False)}")
    else:
        _say(_stands(answer["goal"], answer["met"], day))
        if answer["met"]:
            _say(f"To take it off the list: goals done {number}")
    return 0


def _print_steps(goal: dict) -> None:
    rows = []
    for place, step in enumerate(goal["steps"], 1):
        rows.append((str(place), clean(step["title"]) + ("" if step["done_at"] is None else "  · done")))
    _print_numbered(rows)


def _ask_amount(goal: dict, day: date | None, can_ask: bool) -> float:
    number = goal["id"]
    if not can_ask:
        said = "" if day is None else " " + goalwords.spelled(day)
        raise ValueError(f"How much? goals log {number} <number>{said}")
    unit = clean(goal["unit"])
    if goal["kind"] == "measure":
        question = f"{_name(goal)}. Where are you now? "
    elif goalwords.is_whole(goal):
        question = f"{_name(goal)}. How many {unit}? "
    else:
        question = f"{_name(goal)}. How much{f' ({unit})' if unit else ''}? "
    words = _ask(question)
    if not words:
        raise _Left
    return _amount_of(goal, words.split())


def _reword(daemon, active: list[dict], verb: str, rest: list[str], as_json: bool, can_ask: bool) -> int:
    """goals step and goals edit: the goal, then words of the person's own."""
    name = " ".join(rest)
    if verb == "step":
        # Steps are for these, so another goal with the same word is not meant.
        some = []
        for goal in active:
            if goal["kind"] == "steps":
                some.append(goal)
        found, words = _named(some, rest)
        if not found:
            found, words = _named(active, rest)
    else:
        found, words = _named(active, rest)
    if len(name.split()) < 2:
        raise jobcommands._usage(USAGES[verb])
    goal = _choose(found, name, can_ask)
    text = " ".join(words)
    if verb == "step":
        answer = daemon.post(f"/goals/{goal['id']}/step", {"title": text})
    else:
        text = goalwords.anew(goal, text)
        if can_ask:
            # An edit cannot be undone, so it is shown first.
            _say(f"Now:  {_understood(goal)}")
            for then in daemon.post("/goals", {"text": text, "save": False})["goals"]:
                _say(f"Then: {clean(then['understood'])}")
                going = _steps_that_go(goal, then)
                if going:
                    _say(f"These steps go: {', '.join(going)}")
            if not _is_yes(_ask("Enter saves it, n does not: ")):
                raise _Left
        answer = daemon.post(f"/goals/{goal['id']}/edit", {"text": text})
    if as_json:
        jobcommands._print_json(answer)
    else:
        _say(_stands(answer["goal"], answer["met"]))
    return 0


def _understood(goal: dict) -> str:
    """Say an open goal as it was understood, with its number, its date and its steps."""
    today = date.fromtimestamp(time.time())
    read = _read(goal, today)
    titles = []
    for step in goal["steps"]:
        titles.append(step["title"])
    return clean(goalreading.understood({**read, "steps": titles}, today))


def _steps_that_go(goal: dict, then: dict) -> list[str]:
    """Return the steps that new words would remove, as GoalStore.edit does it."""
    kept = set()
    for title in then["steps"]:
        kept.add(todo.key_of(title))
    going = []
    for step in goal["steps"]:
        is_replaced = bool(kept) and step["done_at"] is None and todo.key_of(step["title"]) not in kept
        # A goal of another kind shows no steps.
        if then["kind"] != "steps" or is_replaced:
            going.append(clean(step["title"]))
    return going


def _named(items: list[dict], rest: list[str]) -> tuple[list[dict], list[str]]:
    """Split the goal's name from what follows it. A quoted name is an argument of its own."""
    if len(rest) > 1 and " " in rest[0]:
        found = goalwords.find(items, rest[0].split())
        if found:
            return found, rest[1:]
    return goalwords.split_name(items, " ".join(rest).split())


def _open(daemon, name: str, as_json: bool, can_ask: bool) -> int:
    """goals open: take up a finished or dropped goal again."""
    finished = []
    for goal in daemon.get("/goals?all=1")["goals"]:
        if goal["state"] != "active":
            finished.append(goal)
    found = goalwords.find(finished, name.split())
    if not found:
        raise ValueError(f'No finished or dropped goal fits "{name}". See them: goals all')
    answer = daemon.post(f"/goals/{_choose(found, name, can_ask)['id']}/move", {"state": "active"})
    if as_json:
        jobcommands._print_json(answer)
    else:
        _say(f"Open again: {_stands(answer['goal'], False)}")
    return 0


def _move(daemon, goal: dict, state: str, day: date | None, as_json: bool) -> int:
    answer = daemon.post(f"/goals/{goal['id']}/move", {"state": state, "day": None if day is None else day.isoformat()})
    if as_json:
        jobcommands._print_json(answer)
        return 0
    if state == "done":
        _say(f"{_on(day)}{_name(answer['goal'])}: done. {WELL_DONE}")
    else:
        _say(f"Dropped: {_name(answer['goal'])}")
    _say("What you logged stays: goals all. To take this back: goals undo")
    return 0


def _undo(daemon, as_json: bool) -> int:
    answer = daemon.post("/goals/undo")
    if as_json:
        jobcommands._print_json(answer)
        return 0 if answer["undone"] else 1
    goal = answer["goal"]
    if not answer["undone"]:
        edit = f"goals edit {goal['id']} <words>"
        way = {
            "added": f"was to add {_name(goal)}, which undo leaves. To take it off the list: goals drop {goal['id']}",
            "edited": f"was an edit of {_name(goal)}, which undo leaves. To change it again: {edit}",
            "step added": f"was a new step of {_name(goal)}, which undo leaves. To say its steps anew: {edit}",
        }
        raise ValueError(f"The last change {way[answer['what']]}")
    if answer["what"] == "step":
        what = f'the step "{clean(answer["step"])}" is open again'
    elif answer["what"] == "entry" and goal["kind"] == "habit":
        what = f"{_short_day(date.fromisoformat(answer['day']))} is not logged any more"
    elif answer["what"] == "entry":
        what = f"{goals.amount_words(answer['value'], clean(goal['unit']))} of {_short_day(date.fromisoformat(answer['day']))} is not logged any more"
    elif answer["what"] == "active":
        # It is off the list again, so how it stands says nothing.
        _say(f"Taken back: {_name(goal)} is {goal['state']} again.")
        return 0
    else:
        what = f"it is no longer {answer['what']}"
    _say(f"Taken back: {what}.")
    _say(_stands(goal, False))
    for also in answer["also"]:
        _say(f"Its day of cardio went with it. {_stands(also, False)}")
    return 0


# Questions


def _choose(found: list[dict], name: str, can_ask: bool) -> dict:
    """Return the one goal that is meant, after asking if several fit."""
    if not found:
        raise ValueError(f'No open goal fits "{name}". See them: goals')
    if len(found) == 1:
        return found[0]
    if not can_ask:
        named = []
        for goal in found:
            named.append(f"{goal['id']} {_name(goal)}")
        raise ValueError(f'Several goals fit "{name}": {", ".join(named)}. Say it with its number.')
    _say("Several goals fit:")
    rows = []
    for goal in found:
        rows.append((str(goal["id"]), _name(goal)))
    _print_numbered(rows)
    answer = _ask("Which one? Its number, or Enter to leave it: ")
    for goal in found:
        if answer == str(goal["id"]):
            return goal
    raise _Left


def _is_yes(answer: str | None) -> bool:
    """Enter alone is a yes, and leaving with Ctrl-C is none."""
    return answer is not None and answer.casefold() in ("", "y", "yes")


def _ask(question: str) -> str | None:
    """Return what was typed, or None if the person left with Ctrl-C or Ctrl-D."""
    console = Console()
    # All but its last line is printed, since input breaks a long one within a word.
    lines = Text(question.rstrip()).wrap(console, max(console.width - 1, 1))
    for line in lines[:-1]:
        console.print(line)
    try:
        return input(lines[-1].plain.rstrip() + " ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
