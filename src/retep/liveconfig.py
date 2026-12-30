"""Changes the settings of the running daemon and config.toml together."""

import threading
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import fields, replace

from retep import config as settings
from retep.config import Config

# One change at a time, or two would each save a copy without the other's.
_changing = threading.Lock()
# How often each setting went from on to off since the daemon began.
_times_off: Counter[str] = Counter()
_held: list[str] = []  # settings that stay off for now, whatever is asked for


def unchanged() -> threading.Lock:
    """Return what to hold while a setting is checked and acted on in one step.

    A change waits meanwhile, so hold it for a moment only, and never call change within.
    """
    return _changing


def times_off(name: str) -> int:
    """Return how often a setting was turned off so far.

    If that is more than before, a yes from then has ended, also if there is a new one now.
    """
    return _times_off[name]


@contextmanager
def held_off(config: Config, name: str) -> Iterator[bool]:
    """Turn a setting off, and let nothing turn it on until the block ends. Gives whether it was on.

    Both are one step, so no yes can come between. If it cannot be saved, the block does not run.
    """
    was_on = []

    def note(latest: Config) -> None:
        was_on.append(getattr(latest, name) or getattr(config, name))
        setattr(latest, name, False)

    with _changing:
        _held.append(name)
    try:
        change(config, note)
        yield was_on[0]
    finally:
        with _changing:
            _held.remove(name)


def is_held(name: str) -> bool:
    """Say whether a setting cannot be turned on now. Ask within change, which nothing can interrupt."""
    return name in _held


def change(config: Config, apply: Callable[[Config], None]) -> None:
    """Let apply change the settings on disk, keeping edits the user made by hand.

    The running settings then become what is on disk. If that cannot be read or saved,
    this raises ValueError, TypeError or OSError, and nothing has changed.
    """
    with _changing:
        latest = settings.load()
        is_new = latest is None
        if is_new:
            # A copy, so a failed save leaves the running settings as they were.
            latest = replace(config)
        before = deepcopy(latest)
        if latest.lists is None and config.lists is not None:
            # They could not be saved at the start, or the line was deleted since. Without them,
            # new to-dos would go to the wrong list.
            latest.lists = list(config.lists)
        apply(latest)
        for name in _held:
            setattr(latest, name, False)  # Also if it was edited by hand.
        if is_new or latest != before:
            settings.save(latest)
        # Other threads share this object. Exclusions go first, so they apply soonest.
        config.exclude = latest.exclude
        for field in fields(Config):
            if getattr(config, field.name) is True and getattr(latest, field.name) is False:
                _times_off[field.name] += 1
            setattr(config, field.name, getattr(latest, field.name))
