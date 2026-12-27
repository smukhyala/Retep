"""Changes the settings of the running daemon and config.toml together."""

import threading
from collections import Counter
from collections.abc import Callable
from copy import deepcopy
from dataclasses import fields, replace

from retep import config as settings
from retep.config import Config

# One change at a time, or two would each save a copy without the other's.
_changing = threading.Lock()
# How often each setting went from on to off since the daemon began.
_times_off: Counter[str] = Counter()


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
        apply(latest)
        if is_new or latest != before:
            settings.save(latest)
        # Other threads share this object. Exclusions go first, so they apply soonest.
        config.exclude = latest.exclude
        for field in fields(Config):
            if getattr(config, field.name) is True and getattr(latest, field.name) is False:
                _times_off[field.name] += 1
            setattr(config, field.name, getattr(latest, field.name))
