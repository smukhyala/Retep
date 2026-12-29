"""The one reminder a day: what is due by the end of tomorrow, and habits that are still open today.

It goes to the Mac's own notifications and nowhere else, so it is the one message that may name
a habit.
"""

import logging
import time
from collections.abc import Callable
from datetime import date, timedelta

from retep import paths
from retep.render import clean, first_line

EARLIEST = 12  # o'clock
SHOWN = 2  # titles of what is due in one notification
HABITS_SHOWN = 3
LENGTH = 180  # characters of a text that notifier.tell shows
TITLE_LENGTH = 50
SHORTEST_TITLE = 10

log = logging.getLogger(__name__)


class Evening:
    """Decides once a day, from the chosen hour on, whether there is something to say."""

    def __init__(self, due: Callable[[float], list[dict]], habits: Callable[[float], list[str]] | None = None):
        """due returns what is on the list, as render.due_items does.

        habits returns the titles of the habits that need today and are not logged.
        """
        self._due = due
        self._habits = habits

    def look(self, now: float, hour: int) -> tuple[str, str] | None:
        """Return a title and a text, or None. The day counts as told either way."""
        clock = time.localtime(now)
        if hour == 0 or clock.tm_hour < hour:
            return None
        today = date.fromtimestamp(now)
        file = paths.home() / "evening-told"
        if file.exists() and file.read_text(encoding="utf-8", errors="replace").strip() == today.isoformat():
            return None
        items = open_until_tomorrow(self._due(now), now)
        # First, so that a notification that fails is not tried every few seconds.
        file.write_text(today.isoformat() + "\n", encoding="utf-8")
        # Last, so that a habit that was logged while the rest was looked up is not named.
        habits = self._open_habits(now)
        return None if not items and not habits else words(items, habits)

    def _open_habits(self, now: float) -> list[str]:
        if self._habits is None:
            return []
        try:
            return self._habits(now)
        except Exception as error:
            # What is due is still told. Only the kind is logged: the text may hold a goal's words.
            log.warning("the goals could not be read for the evening: %s", type(error).__name__)
            return []


def open_until_tomorrow(items: list[dict], now: float) -> list[dict]:
    """Return what is due today or tomorrow, also what was due earlier today."""
    today = date.fromtimestamp(now)
    tomorrow = today + timedelta(days=1)
    found = []
    for item in items:
        if today <= date.fromtimestamp(item["due"]) <= tomorrow:
            found.append(item)
    return found


def words(items: list[dict], habits: list[str]) -> tuple[str, str]:
    """Return the title and text of the notification, for what is due, habits, or both."""
    title = "Your habits today"
    if items:
        count = len(items)
        title = f"{count} thing{'' if count == 1 else 's'} still open, due by tomorrow night"
    # Long titles are cut further until everything has room, and the habits are not cut off.
    length = TITLE_LENGTH
    text = _text(items, habits, length)
    while len(text) > LENGTH and length > SHORTEST_TITLE:
        length -= 1
        text = _text(items, habits, length)
    return title, text


def _text(items: list[dict], habits: list[str], length: int) -> str:
    said = []
    commands = []
    if items:
        parts = []
        for item in items[:SHOWN]:
            parts.append(f"{first_line(item['title'], length)} ({clean(item['when'])})")
        due = ", ".join(parts)
        if len(items) > SHOWN:
            due += f" and {len(items) - SHOWN} more"
        said.append(due)
        commands.append("retep todo")
    if habits:
        names = []
        for habit in habits[:HABITS_SHOWN]:
            names.append(first_line(habit, length))
        still = "Still open today: " + ", ".join(names)
        if len(habits) > HABITS_SHOWN:
            still += f" and {len(habits) - HABITS_SHOWN} more"
        said.append(still)
        commands.append("retep goals")
    return ". ".join(said) + ". See: " + ", ".join(commands)


def parse_hour(text: str) -> int | None:
    """Read an hour such as 19, 19:00 or 7pm. None if it is not one from noon on."""
    plain = text.casefold().replace(" ", "").removesuffix(":00")
    add = 0
    if plain.endswith("pm"):
        plain = plain.removesuffix("pm").removesuffix(":00")
        add = 0 if plain == "12" else 12
        if not plain.isdecimal() or not 1 <= int(plain) <= 12:
            return None
    if not (plain.isascii() and plain.isdecimal()) or len(plain) > 2:
        return None
    hour = int(plain) + add
    return hour if EARLIEST <= hour <= 23 else None
