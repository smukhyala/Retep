"""How a goal stands, and how its amounts are said. goalreading reads the words of one.

Nothing here has a clock, a store or a file: today is given.

A goal is {"title", "kind", "target", "unit", "due"}. kind is "habit" (target is days a week),
"count" (the sum of what is logged), "measure" (the last value logged) or "steps". due is a date
or None. A stored goal also has "added", the day it was added, "state", and for a habit whose days
were changed "earlier_targets": [{"until": the day of the change, "target"}], the oldest first.
"""

import math
import re
from datetime import date, timedelta

from retep import todo

MONEY_SIGNS = ("$", "€", "£")
MONEY_WORDS = ("bucks", "chf", "dollar", "dollars", "eur", "euro", "euros", "gbp", "usd")
# Units that may be written onto their number, as in 70kg. After one, no more words are the unit.
MEASUREMENTS = (
    "kg", "lb", "lbs", "g", "km", "mi", "mile", "miles", "cm", "m", "h", "hr", "hrs", "hour", "hours", "min", "mins",
    "minute", "minutes",
)
# What has no negative value: weights, distances, times, money and percent.
NEVER_BELOW_ZERO = (
    *MEASUREMENTS, *MONEY_SIGNS, *MONEY_WORDS, "%", "percent", "kgs", "kilo", "kilos", "kilogram", "kilograms", "gram",
    "grams", "pound", "pounds", "stone", "meter", "meters", "metre", "metres", "kilometer", "kilometers", "kilometre",
    "kilometres",
)
# What one of these is called, where dropping an "s" is wrong.
ONE_OF = {
    "people": "person", "children": "child", "men": "man", "women": "woman", "feet": "foot", "potatoes": "potato",
    "tomatoes": "tomato", "loaves": "loaf", "yes": "yes",
}
PERIODS = {"day": 1, "week": 7, "month": 30.44}  # days
DISTANCES = ("km", "kilometer", "kilometers", "kilometre", "kilometres", "mi", "mile", "miles", "m", "meters", "metres")
RUNS = r"(?:runs?|running|jogs?|jogging)"
HUGE = 1_000_000_000  # from here on, a number is a slip, unless the target is that large


def is_run(goal: dict) -> bool:
    """Say whether what is logged for a goal is a run: a distance or a number of runs, or a habit of running."""
    if goal["kind"] == "count":
        unit = goal["unit"].casefold()
        names_it = re.search(rf"\b{RUNS}\b", goal["title"], re.I) is not None
        return re.fullmatch(RUNS, unit) is not None or (names_it and unit in DISTANCES)
    # Not "Run the shop" or "Run errands".
    return goal["kind"] == "habit" and re.fullmatch(rf"(?:go )?(?:for a |on a )?{RUNS}", goal["title"].strip(), re.I) is not None


def is_cardio(goal: dict) -> bool:
    """Say whether a goal is a habit that a run is a day of."""
    return goal["kind"] == "habit" and re.search(r"\bcardio\b", goal["title"], re.I) is not None


def said_day(day: date) -> str:
    """Say a day with its year, such as "31 Dec 2027"."""
    return f"{day.day} {todo.MONTHS[day.month - 1][:3].capitalize()} {day.year}"


def amount_words(value: float, unit: str) -> str:
    """Say an amount with its unit, such as "5,000 dollars", "$50", "20%" or "1 book"."""
    if value == int(value):
        said = f"{int(value):,}"
    elif unit in MONEY_SIGNS or unit.casefold() in MONEY_WORDS:
        said = f"{value:,.2f}"
    else:
        said = f"{value:,.2f}".rstrip("0")
    if unit in MONEY_SIGNS:
        return unit + said
    if unit == "%":
        return said + unit
    if abs(value) == 1:
        unit = _singular(unit)
    return f"{said} {unit}".rstrip()


def _singular(unit: str) -> str:
    """Return a unit as it is said of one, so "travel notes" as "travel note"."""
    start, space, word = unit.rpartition(" ")
    plain = word.casefold()
    if plain in ONE_OF:
        word = ONE_OF[plain]
    elif plain.endswith("ies") and not plain.endswith(("movies", "pies", "cookies", "calories", "selfies", "smoothies", "brownies", "series")):
        word = word[:-3] + "y"
    elif plain.endswith(("ches", "shes", "sses", "xes")):
        word = word[:-2]
    elif len(plain) > 2 and plain.endswith("s") and not plain.endswith(("ss", "us", "is", "series")):
        word = word[:-1]
    return start + space + word


def _needs(remaining: float, unit: str, due: date, today: date) -> str:
    """Say what gets there, such as "2 a month" or "$50 a week". Empty once the due day has passed."""
    rate = _rate(remaining, due, today)
    if rate is None:
        return ""
    return f"{amount_words(rate[0], unit if unit in MONEY_SIGNS else '')} a {rate[1]}"


def _rate(remaining: float, due: date, today: date) -> tuple[int, str] | None:
    """Return how much gets there in each day, week or month, and which of these."""
    days = (due - today).days + 1
    if remaining <= 0 or days <= 0:
        return None
    a_day = remaining / days
    if days <= 7:
        rate, period = a_day, "day"
    elif a_day * 30.44 <= 4 and days >= 30:
        rate, period = a_day * 30.44, "month"
    elif a_day <= 0.75:
        rate, period = a_day * 7, "week"
    elif a_day <= 1:
        rate, period = 1, "day"
    elif a_day < 5:
        rate, period = a_day * 7, "week"
    else:
        rate, period = a_day, "day"
    return math.ceil(rate - 1e-9), period


def progress(goal: dict, entries: list[dict], steps: list[dict], today: date) -> dict:
    """Return how a goal stands.

    entries are {"day", "value"}, those of one day in the order they were made. steps are
    {"title", "done_at"}. "week" runs from Monday, with None for days to come, and for days before
    the goal was added unless they were logged: nothing was missed then. "behind" is in the goal's
    unit, and 0 unless it is a whole one or more, and as much as an even pace has in one period of
    "needs", or in a week while the due day is a week or more away. "needs" is a rate such as
    "2 a month", but after the due day a goal that is not met is "behind" and "needs" is "the date has passed".
    "behind" is then what is left, in whole units. A habit is left as it is, and so is a measure
    with nothing logged.
    """
    found = {
        "state": "on_pace", "value": None, "target": goal["target"], "fraction": None, "week": [None] * 7,
        "done_this_week": 0, "streak": 0, "streak_unit": "weeks", "behind": 0, "needs": "", "next_step": None,
        "needs_today": False,
    }
    if goal["kind"] == "habit":
        _habit_progress(found, goal, entries, today)
    elif goal["kind"] == "count":
        _count_progress(found, goal, entries, today)
    elif goal["kind"] == "measure":
        _measure_progress(found, goal, entries, today)
    else:
        _steps_progress(found, goal, steps, today)
    if goal.get("state") == "done":
        found["state"] = "met"
    if goal.get("state", "active") != "active":
        found["needs_today"] = False
    return found


def _habit_progress(found: dict, goal: dict, entries: list[dict], today: date) -> None:
    days = set()
    for entry in entries:
        if entry["value"] > 0:
            days.add(entry["day"])
    monday = today - timedelta(days=today.weekday())
    added = goal.get("added")
    weeks = {}
    for day in days:
        start = day - timedelta(days=day.weekday())
        weeks[start] = weeks.get(start, 0) + 1
    for number_of_day in range(7):
        day = monday + timedelta(days=number_of_day)
        if day in days:
            found["week"][number_of_day] = True
        elif day <= today and (added is None or day >= added):
            found["week"][number_of_day] = False
    target = target_in(goal, monday)
    done = weeks.get(monday, 0)
    found.update(value=done, done_this_week=done, fraction=min(done / target, 1))
    # The week it was added asks for no more days than were left of it.
    first_week = None
    to_meet = target
    if added is not None:
        first_week = added - timedelta(days=added.weekday())
        if monday == first_week:
            to_meet = min(target, 7 - added.weekday())
    if done >= to_meet:
        found["state"] = "met"

    if target == 7:
        found["streak_unit"] = "days"
        # Today is not over, so it does not break a streak.
        day = today if today in days else today - timedelta(days=1)
        while day in days:
            found["streak"] += 1
            day -= timedelta(days=1)
    else:
        if done >= to_meet:
            found["streak"] += 1
        week = monday - timedelta(days=7)
        while True:
            is_first = week == first_week
            asked = target_in(goal, week)
            if weeks.get(week, 0) >= (min(asked, 7 - added.weekday()) if is_first else asked):
                found["streak"] += 1
            elif not is_first:
                break
            # Else the week it was added was not met, which breaks nothing.
            week -= timedelta(days=7)

    # A daily habit needs every day. Another one does when just enough days are left, today among them.
    is_needed = target == 7 or to_meet - done == 7 - today.weekday()
    is_over = goal["due"] is not None and goal["due"] < today
    found["needs_today"] = not is_over and today not in days and is_needed


def target_in(goal: dict, monday: date) -> int:
    """Return the days that a habit was to have in the week from this Monday, as it stood at its end."""
    for earlier in goal.get("earlier_targets", ()):
        if earlier["until"] > monday + timedelta(days=6):
            return int(earlier["target"])
    return int(goal["target"])


def _count_progress(found: dict, goal: dict, entries: list[dict], today: date) -> None:
    value = 0
    for entry in entries:
        value += entry["value"]
    value = max(round(value, 6), 0)
    target = goal["target"]
    found.update(value=value, fraction=min(value / target, 1))
    if value >= target:
        found["state"] = "met"
    else:
        _pace(found, goal, value, target, goal.get("added", today), today)


def _measure_progress(found: dict, goal: dict, entries: list[dict], today: date) -> None:
    """Work out the way from the first value to the target, at an even pace from its day.

    Which way is meant is told by the first value. So one that is already past the target counts
    as going the other way.
    """
    if not entries:
        found["state"] = "unstarted"
        return
    # Sorting keeps the order of those of one day.
    by_day = sorted(entries, key=lambda entry: entry["day"])
    start = by_day[0]["value"]
    value = by_day[-1]["value"]
    target = goal["target"]
    found["value"] = value
    if start == target:
        # There is no way to go, and no telling which way is past it.
        found.update(state="met" if value == target else "open", fraction=1 if value == target else 0)
        return
    way = 1 if target > start else -1
    made = (value - start) * way
    whole = (target - start) * way
    found["fraction"] = min(max(made / whole, 0), 1)
    if made >= whole:
        found["state"] = "met"
    else:
        _pace(found, goal, made, whole, by_day[0]["day"], today)


def _pace(found: dict, goal: dict, made: float, whole: float, start: date, today: date) -> None:
    """Compare what was made with an even way from the start to the due day."""
    due = goal["due"]
    if due is None:
        found["state"] = "open"
        return
    if today > due:
        _passed(found, whole - made)
        return
    # A start after the due day leaves one day, and nothing has passed on the day of the start.
    days = max((due - start).days + 1, 1)
    passed = min(max((today - start).days, 0), days)
    gap = whole * passed / days - made
    rate = _rate(whole - made, due, today)
    # What the even way has in one such day, week or month, and in a week at least until the last one.
    # A gap below that is no reason to say anything. By what is still to be done, nothing would be
    # behind on the last day.
    length = 1 if rate is None else PERIODS[rate[1]]
    if (due - today).days >= 7:
        length = max(length, 7)
    worth = max(math.ceil(whole / days * length - 1e-9), 1)
    if rate is not None and gap >= worth - 1e-9:
        found.update(
            state="behind", behind=math.floor(gap + 1e-9), needs=_needs(whole - made, goal["unit"], due, today)
        )
    elif gap <= -1 + 1e-9:
        found["state"] = "ahead"


def _passed(found: dict, left: float) -> None:
    found.update(state="behind", behind=math.floor(left + 1e-9), needs="the date has passed")


def _steps_progress(found: dict, goal: dict, steps: list[dict], today: date) -> None:
    found["state"] = "open"
    is_late = goal["due"] is not None and goal["due"] < today
    if not steps:
        if is_late:
            _passed(found, 0)
        return
    done = 0
    for step in steps:
        if step["done_at"] is not None:
            done += 1
        elif found["next_step"] is None:
            found["next_step"] = step["title"]
    found.update(value=done, target=len(steps), fraction=done / len(steps))
    if done == len(steps):
        found["state"] = "met"
    elif is_late:
        _passed(found, len(steps) - done)


def problem_with(goal: dict, value: float) -> str | None:
    """Say why nobody can mean this number for a count or a measure, or None if it may be meant."""
    if goal["kind"] == "measure" and value < 0 and goal["unit"].casefold() in NEVER_BELOW_ZERO:
        return "This cannot be below 0."
    if abs(value) >= HUGE and goal["target"] < HUGE:
        return "That number is too large for this goal."
    return None
