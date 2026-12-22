"""Stand-ins for Inbox and KeepAwake that do what their contracts say, without threads."""

import threading
from pathlib import Path

from retep.channel.base import ChannelError


class StandInInbox:
    """Prepares no folder. One named in broken cannot be used."""

    made = []

    def __init__(self, runner=None, jobs=None, store=None, config=None, open_channel=None):
        self.jobs = jobs
        self.config = config
        self.folder = None
        self.error = None
        self.broken = {}
        self.used = []
        self.calls = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        StandInInbox.made.append(self)

    def start(self):
        self.folder = self.config.inbox
        self.calls.append("start")

    def close(self):
        # The database must still be open.
        self.jobs.jobs()
        self.calls.append("close")

    def wake(self):
        self.calls.append("wake")

    def state(self):
        folder = None if self.folder is None else str(self.folder)
        return {"on": folder is not None, "folder": folder, "error": self.error}

    def use(self, folder: Path | None):
        self.entered.set()
        self.release.wait(20)
        if folder is not None and str(folder) in self.broken:
            raise ChannelError(self.broken[str(folder)])
        self.folder = folder
        self.used.append(folder)


class StandInAwake:
    """Holds off sleep whenever it is on."""

    made = []

    def __init__(self, jobs=None, config=None, on_power=None, start=None):
        self.config = config
        self.jobs = jobs
        self.holding = False
        self.error = None
        self.calls = []
        StandInAwake.made.append(self)

    def start(self):
        self.calls.append("start")
        self.holding = self.config.keep_awake

    def close(self):
        self.jobs.jobs()
        self.calls.append("close")

    def wake(self):
        self.calls.append("wake")
        self.holding = self.config.keep_awake

    def state(self):
        return {"on": self.config.keep_awake, "holding": self.holding, "error": self.error}


def install(monkeypatch, daemon) -> None:
    """Let serve() make these instead of the real ones."""
    monkeypatch.setattr(StandInInbox, "made", [])
    monkeypatch.setattr(StandInAwake, "made", [])
    monkeypatch.setattr(daemon, "Inbox", StandInInbox)
    monkeypatch.setattr(daemon, "KeepAwake", StandInAwake)
