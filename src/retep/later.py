"""later: reminders and notes that the person writes down for themselves.

What begins or ends with a time comes back as a notification then. The rest is a note. Words are
read by rules, without a model, and nothing of it reaches an agent or leaves this Mac.
Only the daemon writes the file, so that two commands cannot lose each other's words.

Routes:
    GET  /later            {"items": [{"id", "text", "at": seconds | null, "made_at", "told": bool}]}
    POST /later            body {"text"}; {"item"}
    POST /later/{id}/done  {"item"}, which is gone from then on
"""

import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from rich.console import Console, Group
from rich.text import Text

from retep import client, jobcommands, paths, todo
from retep.redact import redact
from retep.render import add_section, clean, first_line, grid

USAGE = "later [<what> [<when>]] | later note <text> | later done <number> [--json]"
MAX_LENGTH = 1000
MORNING = 9 * 60  # for a day without a time, in minutes
EVENING = 18 * 60
PARTS = {"morning": MORNING, "noon": 12 * 60, "afternoon": 14 * 60, "evening": 19 * 60, "tonight": 20 * 60, "night": 20 * 60}
CLOCK = re.compile(r"(?P<at>at )?(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))? ?(?P<half>am|pm)?", re.I)
SOON = re.compile(r"in (\d{1,4}|an?|half an) ?(minutes?|mins?|m|hours?|hrs?|h)", re.I)
REMIND = re.compile(r"(?:please )?remind me\b[ ,:]*", re.I)
MOST_WORDS = 7  # that say when
# After these, a day belongs to what is said: "the party is friday", "moved to friday".
SAID = ("to", "for", "from", "since", "until", "till", "is", "was", "are", "were", "last", "the", "of")
SHOWN = 3  # below the overview

EXAMPLE = "For example: retep later call the bank tomorrow 9am"


def read(said: str, now: float) -> tuple[str, float | None]:
    """Return what to keep, and when to say it, or None for a note. Raises ValueError."""
    text = " ".join(said.split())
    if len(text) > MAX_LENGTH:
        raise ValueError(f"That has {len(text)} characters, and {MAX_LENGTH} is the most.")
    if redact(text) != text:
        raise ValueError("That looks like it holds a password or key, so it was not kept. A password manager is the place for it.")
    if re.match(r"note\b:?\s+\S", text, re.I):
        return re.sub(r"^note\b:?\s+", "", text, flags=re.I), None
    asked = REMIND.match(text)
    if asked is not None:
        text = text[asked.end() :]
    words = text.split()
    at = None
    left = words
    for size in range(min(MOST_WORDS, len(words)), 0, -1):
        if at is None and (size == len(words) or words[-size - 1].casefold() not in SAID):
            at = _when(words[-size:], now)
            left = words[:-size] if at is not None else words
    for size in range(min(MOST_WORDS, len(words)), 0, -1):
        # "Today I learned" is no reminder, but "tomorrow at 9 call Ann" is.
        is_clear = asked is not None or words[0].casefold() == "in" or _has_clock(words[:size])
        if at is None and is_clear:
            at = _when(words[:size], now)
            left = words[size:] if at is not None else words
    if at is None and re.search(r"\bat \d[\d:]*( ?[ap]m)?$", text, re.I):
        raise ValueError(f"Retep does not understand that time. {EXAMPLE}")
    kept = " ".join(left).strip(" ,")
    if asked is not None:
        kept = re.sub(r"^to\s+", "", kept, flags=re.I)
    if not kept:
        raise ValueError(f"What should Retep keep? {EXAMPLE}")
    return kept, at


def _has_clock(words: list[str]) -> bool:
    return re.search(r"\bat \d|\d ?[ap]m\b|\d:\d\d", " ".join(words), re.I) is not None


def _when(words: list[str], now: float) -> float | None:
    """Read words that say nothing but a time. Raises ValueError if that is earlier today."""
    text = " ".join(words).casefold().replace(",", "")
    soon = SOON.fullmatch(text)
    if soon is not None:
        count = {"a": 1.0, "an": 1.0, "half an": 0.5}.get(soon[1])
        count = float(soon[1]) if count is None else count
        return now + count * (3600 if soon[2].startswith("h") else 60)
    today = date.fromtimestamp(now)
    parts = text.split()
    for size in range(len(parts), -1, -1):
        # The time of day stands before or after the day.
        for clock, day in ((parts[:size], parts[size:]), (parts[len(parts) - size :], parts[: len(parts) - size])):
            minutes = _minutes(clock, bool(day)) if clock else None
            if clock and minutes is None:
                continue
            if not day:
                at = _at(today, minutes)
                return at if at > now else _at(today + timedelta(days=1), minutes)
            if day in (["sun"], ["sat"]) and not clock:
                continue
            end = todo.parse_date(" ".join(day), now)
            if end is None:
                continue
            chosen = date.fromtimestamp(end)
            if chosen == today and minutes is None:
                return _at(today, EVENING) if now < _at(today, EVENING) - 3600 else now + 3600
            at = _at(chosen, MORNING if minutes is None else minutes)
            if at <= now and chosen == today:
                raise ValueError("That time has passed today.")
            return at if at > now else None
    return None


def _minutes(words: list[str], has_day: bool) -> int | None:
    """Read a time of day, in minutes. None if it is none, or could mean something else."""
    text = " ".join(words)
    if text in ("tonight", "noon", "at noon", "this afternoon", "this evening"):
        return PARTS[words[-1]]
    if words[-1] in PARTS and (text == words[-1] or text == "in the " + words[-1]) and (has_day or len(words) > 1):
        return PARTS[words[-1]]
    found = CLOCK.fullmatch(text)
    if found is None or not (found["at"] or found["minute"] or found["half"]):
        return None
    hour = int(found["hour"])
    minute = int(found["minute"] or 0)
    if found["half"] is not None:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if found["half"] == "pm" else 0)
    elif found["minute"] is None and 1 <= hour <= 7:
        hour += 12  # "At 5" is in the afternoon.
    return hour * 60 + minute if hour < 24 and minute < 60 else None


def _at(day: date, minutes: int) -> float:
    return datetime(day.year, day.month, day.day, minutes // 60, minutes % 60).timestamp()


def file() -> Path:
    """Return where it is all kept."""
    return paths.location() / "later.json"


def _load() -> dict:
    try:
        kept = json.loads(file().read_text(encoding="utf-8"))
        return {"next": int(kept["next"]), "items": list(kept["items"])}
    except FileNotFoundError:
        return {"next": 1, "items": []}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"What you wrote down cannot be read, so nothing was changed. See {file()}") from error


def shown() -> list[dict]:
    """Return reminders by time, then notes, the newest first. Nothing if they cannot be read."""
    try:
        return _sorted(_load()["items"])
    except ValueError:
        return []


def _sorted(items: list[dict]) -> list[dict]:
    def place(item: dict) -> tuple:
        return item["at"] is None, item["at"] or -item["made_at"]

    return sorted(items, key=place)


class Later:
    """Keeps the file. Safe to share between threads."""

    def __init__(self):
        self._lock = threading.Lock()

    def items(self) -> list[dict]:
        """Return everything as shown does. Raises ValueError if it cannot be read."""
        with self._lock:
            return _sorted(_load()["items"])

    def add(self, said: str, now: float) -> dict:
        """Keep what was said, and return it. Raises ValueError."""
        text, at = read(said, now)
        with self._lock:
            kept = _load()
            item = {"id": kept["next"], "text": text, "at": at, "made_at": now, "told": False}
            kept["next"] += 1
            kept["items"].append(item)
            _save(kept)
        return item

    def done(self, number: int) -> dict:
        """Take one away, and return it. Raises ValueError for a number that is not there."""
        with self._lock:
            kept = _load()
            for item in kept["items"]:
                if item["id"] == number:
                    kept["items"].remove(item)
                    _save(kept)
                    return item
        raise ValueError(f"There is no {number}. See them: retep later")

    def look(self, now: float, tell: Callable[[str, str], bool]) -> None:
        """Tell each reminder whose time has come, until tell says that it was shown."""
        for item in self.items():
            if item["at"] is not None and item["at"] <= now and not item["told"]:
                if tell("Reminder", f"{first_line(item['text'], 120)} · Done? retep later done {item['id']}"):
                    self._mark(item["id"])

    def _mark(self, number: int) -> None:
        with self._lock:
            kept = _load()
            for item in kept["items"]:
                if item["id"] == number:
                    item["told"] = True
            _save(kept)


def _save(kept: dict) -> None:
    target = paths.home() / "later.json"
    temporary = target.with_suffix(".json.new")
    temporary.write_text(json.dumps(kept, indent=1, ensure_ascii=False), encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, target)


class LaterRequest(BaseModel):
    text: str = Field(max_length=10_000)


def add_later_routes(app: FastAPI, later: Later) -> None:
    """Add every route above to the daemon's application."""

    @app.get("/later")
    def items():
        try:
            return {"items": later.items()}
        except ValueError as error:
            return JSONResponse({"detail": str(error)}, status_code=400)

    @app.post("/later")
    def add(body: LaterRequest):
        try:
            return {"item": later.add(body.text, time.time())}
        except (ValueError, OSError) as error:
            return JSONResponse({"detail": str(error)}, status_code=400)

    @app.post("/later/{number}/done")
    def done(number: int):
        try:
            return {"item": later.done(number)}
        except (ValueError, OSError) as error:
            return JSONResponse({"detail": str(error)}, status_code=400)


def when(at: float, now: float) -> str:
    """Return a time as the person would say it."""
    clock = time.localtime(at)
    days = (date.fromtimestamp(at) - date.fromtimestamp(now)).days
    day = f"{time.strftime('%a', clock)} {clock.tm_mday} {time.strftime('%b', clock)}"
    if days >= 300:
        day += f" {clock.tm_year}"
    day = {-1: "yesterday", 0: "today", 1: "tomorrow"}.get(days, day)
    return f"{day} {time.strftime('%H:%M', clock)}"


def near(items: list[dict], now: float) -> list[dict]:
    """Return the reminders for today, and those from before that are not done."""
    found = []
    for item in items:
        if item["at"] is not None and date.fromtimestamp(item["at"]) <= date.fromtimestamp(now):
            found.append(item)
    return found


def add_near(parts: list, items: list[dict], now: float) -> None:
    """Add today's reminders to a screen, and say how much else there is."""
    pressing = near(items, now)[:SHOWN]
    if pressing:
        add_section(parts, "REMINDERS", grid(rows(pressing, now)))
    more = len(items) - len(pressing)
    if more:
        parts.append(Text(f"  {more} {'more ' if pressing else ''}written down for later: /later", style="dim"))


def rows(items: list[dict], now: float) -> list[tuple[str, ...]]:
    """Return number, time and text of each. Notes have no time."""
    found = []
    for item in items:
        if item["at"] is None:
            found.append((str(item["id"]), clean(item["text"])))
        else:
            found.append((str(item["id"]), when(item["at"], now), clean(item["text"])))
    return found


def run_later(args: list[str], as_json: bool) -> int:
    """later: write something down, list it all, or take one off."""
    said = " ".join(args).strip()
    daemon = client.Client()
    now = time.time()
    if not said:
        items = daemon.get("/later")["items"]
        if as_json:
            jobcommands._print_json({"items": items})
            return 0
        Console().print(_render(items, now))
        return 0
    finished = re.fullmatch(r"done #?(\d{1,9})", said, re.I)
    try:
        if finished is not None:
            item = daemon.post(f"/later/{finished[1]}/done")["item"]
        else:
            item = daemon.post("/later", {"text": said})["item"]
    except client.RequestFailed as error:
        print(clean(error), file=sys.stderr)
        return 1
    if as_json:
        jobcommands._print_json({"item": item})
    elif finished is not None:
        print(f"Done: {clean(item['text'])}")
    elif item["at"] is None:
        print(f"Kept as note {item['id']}: {clean(item['text'])}")
    else:
        print(f"Reminder {item['id']}, {when(item['at'], now)}: {clean(item['text'])}")
        print(f"  Not right? retep later done {item['id']}, and say it anew.")
    return 0


def _render(items: list[dict], now: float) -> Group:
    parts = []
    reminders = []
    notes = []
    for item in items:
        (notes if item["at"] is None else reminders).append(item)
    if reminders:
        add_section(parts, "REMINDERS", grid(rows(reminders, now)))
    if notes:
        add_section(parts, "NOTES", grid(rows(notes, now)))
    if not items:
        parts.append(Text("Nothing is written down."))
        parts.append(Text(f"{EXAMPLE}. Without a time, it is a note.", style="dim"))
    else:
        parts.append(Text("\nTake one off: retep later done <number>", style="dim"))
    return Group(*parts)
