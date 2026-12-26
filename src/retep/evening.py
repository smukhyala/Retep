"""The one reminder a day: what is due by the end of tomorrow and still open."""

import logging
import time
from collections.abc import Callable
from datetime import date

from retep import paths, todo
from retep.render import DAY, clean, first_line

EARLIEST = 12  # o'clock
SHOWN = 2  # titles in one notification

log = logging.getLogger(__name__)


class Evening:
    """Decides once a day, from the chosen hour on, whether there is something to say."""

    def __init__(self, due: Callable[[float], list[dict]]):
        """due returns what is on the list, as render.due_items does."""
        self._due = due

    def look(self, now: float, hour: int) -> tuple[str, str] | None:
        """Return a title and a text, or None. The day counts as told either way."""
        clock = time.localtime(now)
        if hour == 0 or clock.tm_hour < hour:
            return None
        today = date.fromtimestamp(now)
        file = paths.home() / "evening-told"
        if file.exists() and file.read_text(encoding="utf-8").strip() == today.isoformat():
            return None
        items = open_until_tomorrow(self._due(now), now)
        # First, so that a notification that fails is not tried every few seconds.
        file.write_text(today.isoformat() + "\n", encoding="utf-8")
        return None if not items else words(items)


def open_until_tomorrow(items: list[dict], now: float) -> list[dict]:
    """Return what is due today or tomorrow, also what was due earlier today."""
    today = date.fromtimestamp(now)
    until = todo.end_of(date.fromtimestamp(now + DAY))
    found = []
    for item in items:
        if item["due"] <= until and date.fromtimestamp(item["due"]) >= today:
            found.append(item)
    return found


def words(items: list[dict]) -> tuple[str, str]:
    """Return the title and text of the notification."""
    count = len(items)
    title = f"{count} thing{'' if count == 1 else 's'} still open, due by tomorrow night"
    parts = []
    for item in items[:SHOWN]:
        parts.append(f"{first_line(item['title'], 50)} ({clean(item['when'])})")
    text = ", ".join(parts)
    if count > SHOWN:
        text += f" and {count - SHOWN} more"
    return title, text + ". See: retep todo"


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
