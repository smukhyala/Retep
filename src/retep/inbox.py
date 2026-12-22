"""The thread that reads job files, submits and cancels jobs, and publishes results.

config.inbox is read once, by start(). After that use() decides, and it leaves config alone:
whoever calls it saves the setting. use() prepares the new channel first. If that fails or
takes longer than 60 seconds, it raises ChannelError and goes on with what it had.
"""

from collections.abc import Callable
from pathlib import Path

from retep.channel.base import Channel
from retep.config import Config
from retep.jobstore import JobStore
from retep.runner import Runner
from retep.store import Store


class Inbox:
    """Owns the channel that phone jobs come through. Off while it has no folder."""

    def __init__(
        self,
        runner: Runner,
        jobs: JobStore,
        store: Store,
        config: Config,
        open_channel: Callable[[Path], Channel],
    ):
        """Prepare to read the channel that open_channel makes of a folder."""
        raise NotImplementedError

    def start(self) -> None:
        """Begin looking in config.inbox, in the background. Never raises for a bad folder."""
        raise NotImplementedError

    def close(self) -> None:
        """Stop looking, within 5 seconds even if a file operation hangs."""
        raise NotImplementedError

    def wake(self) -> None:
        """Look again now."""
        raise NotImplementedError

    def state(self) -> dict:
        """Return {"on": bool, "folder": str | None, "error": str | None}, without waiting."""
        raise NotImplementedError

    def use(self, folder: Path | None) -> None:
        """Prepare this folder and switch to it, or raise ChannelError. None turns it off."""
        raise NotImplementedError
