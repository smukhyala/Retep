"""Goals as facts for a reasoner, for a question of the person's own.

What can be counted is counted here, so that a model only has to put it into words.
"""

import logging
from datetime import date, timedelta

from retep import goals
from retep.goalstore import GoalStore
from retep.models import Fact
from retep.reasoner.base import ReasonerError
from retep.redact import redact_value

MOST_ENTRIES = 200  # of one goal, the newest
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
UNREADABLE = "The goals could not be read."

log = logging.getLogger(__name__)


def facts_of(store: GoalStore, now: float) -> list[Fact]:
    """Return a fact for each open goal, or raise ReasonerError, which says nothing of what is in them."""
    today = date.fromtimestamp(now)
    found = []
    try:
        for goal in store.goals("active"):
            value = _value(goal, store.entries(goal["id"]), store.steps(goal["id"]), today)
            found.append(Fact(f"retep.goal:{goal['id']}", None, "goals", "retep.goal", redact_value(value), "the person", now))
    except Exception as error:
        # SQLite and others put what they read into the text of an error.
        log.warning("the goals could not be read for a question: %s", type(error).__name__)
        raise ReasonerError(UNREADABLE) from None
    return found


def _value(goal: dict, entries: list[dict], steps: list[dict], today: date) -> dict:
    progress = goals.progress(goal, entries, steps, today)
    value = {
        "title": goal["title"], "kind": goal["kind"], "target": goal["target"], "unit": goal["unit"],
        "due": None if goal["due"] is None else str(goal["due"]), "added": str(goal["added"]),
        "state": progress["state"], "now": progress["value"], "needs": progress["needs"],
    }
    if goal["kind"] == "steps":
        value["steps"] = []
        for step in steps:
            value["steps"].append({"title": step["title"], "done": step["done_at"] is not None})
        return value
    value["logged"] = []
    for entry in entries[-MOST_ENTRIES:]:
        day = _day(entry["day"])
        value["logged"].append({"day": str(day), "weekday": WEEKDAYS[day.weekday()], "value": entry["value"]})
    if goal["kind"] == "habit":
        value["target"] = f"{int(goal['target'])} days a week"
        value["done_this_week"] = progress["done_this_week"]
        value["in_a_row"] = f"{progress['streak']} {progress['streak_unit']}"
        value["by_weekday"] = by_weekday(goal, entries, today)
    return value


def by_weekday(goal: dict, entries: list[dict], today: date) -> dict:
    """Count for each weekday how many of its days were logged, since the habit began.

    Today counts only if it is logged, since it is not over.
    """
    logged = set()
    day = _day(goal["added"])
    for entry in entries:
        logged.add(_day(entry["day"]))
        day = min(day, _day(entry["day"]))
    counted = {}
    for name in WEEKDAYS:
        counted[name] = {"logged": 0, "of": 0}
    while day <= today:
        if day in logged or day < today:
            counts = counted[WEEKDAYS[day.weekday()]]
            counts["of"] += 1
            counts["logged"] += day in logged
        day += timedelta(days=1)
    return counted


def _day(day: date | str) -> date:
    return date.fromisoformat(str(day))
