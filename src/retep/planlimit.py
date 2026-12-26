"""Tells from an agent's last words that its plan is used up, and when that plan resets."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from retep import usage

# Not a spend limit or credits: waiting does not bring those back. Nor the limit of fast mode.
USED_UP = re.compile(
    r"hit your (?!fast\b)(?![^.]{0,40}\bspend\b)[^.]{0,40}\blimit"
    r"|usage limit reached|\d-hour limit reached",
    re.IGNORECASE,
)
LONGEST = 35 * usage.DAY  # a reset further away than this was misread


@dataclass
class UsedUp:
    """A plan with nothing left. resets_at is None if the agent did not say when."""

    resets_at: float | None


def is_used_up(words: str | None) -> bool:
    """Say whether an agent gave up because of its plan."""
    return words is not None and USED_UP.search(words) is not None


def sensible(resets_at: float | None, said_at: float) -> float | None:
    """Return a reset if it can be one, seen from when it was told."""
    if resets_at is None or not said_at - usage.DAY < resets_at < said_at + LONGEST:
        return None
    return resets_at


def codex_reset(words: str, said_at: float) -> float | None:
    """Read "try again at 3:05 PM", "at Jan 5th, 2027 3:05 PM" or "in 2 days 3 hours 5 minutes".

    Codex means the time of this Mac, and leaves out the date if it is today.
    """
    found = re.search(r"try again at (?:(\w{3}) (\d+)\w\w, (\d{4}) )?(\d+:\d\d [AP]M)", words, re.IGNORECASE)
    if found is not None:
        said = datetime.fromtimestamp(said_at)
        day = said.strftime("%b %d %Y")
        if found[1] is not None:
            day = f"{found[1]} {found[2]} {found[3]}"
        try:
            then = datetime.strptime(f"{day} {found[4]}", "%b %d %Y %I:%M %p")
        except ValueError:
            return None
        # Seconds are left out, so a time just before is still today's.
        if found[1] is None and then < said - timedelta(minutes=5):
            then += timedelta(days=1)
        return then.timestamp()
    found = re.search(r"try again in ((?:\d+ (?:day|hour|minute)s?[ ,]*)+)", words, re.IGNORECASE)
    if found is None:
        return None
    seconds = 0
    for number, unit in re.findall(r"(\d+) (day|hour|minute)", found[1].lower()):
        seconds += int(number) * {"day": usage.DAY, "hour": 3600, "minute": 60}[unit]
    return said_at + seconds


def claude_reset(words: str, said_at: float) -> float | None:
    """Read "resets 3pm (America/Los_Angeles)" or "resets Jan 5 at 3pm (America/Los_Angeles)"."""
    found = re.search(r"resets (?:at )?([^()\n]+ \([\w/+-]+\))", words)
    if found is None:
        return None
    return usage._read_moment(found[1], said_at)
