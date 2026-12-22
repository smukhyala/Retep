"""Keeps the Mac from sleeping while it is idle, when the person has asked for that.

config.keep_awake is read at every look, so changing it and calling wake() applies it.
"""

from collections.abc import Callable
from subprocess import Popen

from retep.config import Config
from retep.jobstore import JobStore


class KeepAwake:
    """Owns the one helper process that holds off sleep."""

    def __init__(
        self,
        jobs: JobStore,
        config: Config,
        on_power: Callable[[], bool],
        start: Callable[[], Popen],
    ):
        """Prepare to hold off sleep: on_power says whether to, and start starts the helper."""
        raise NotImplementedError

    def start(self) -> None:
        """Begin looking every 15 seconds, in the background."""
        raise NotImplementedError

    def close(self) -> None:
        """Stop looking, and end the helper."""
        raise NotImplementedError

    def wake(self) -> None:
        """Look again now."""
        raise NotImplementedError

    def state(self) -> dict:
        """Return {"on": bool, "holding": bool, "error": str | None}, without waiting."""
        raise NotImplementedError


def is_on_power() -> bool:
    """Say whether the Mac is on power, as one without a battery always is."""
    raise NotImplementedError


def start_caffeinate() -> Popen:
    """Start a caffeinate that holds off idle sleep until this process ends."""
    raise NotImplementedError
