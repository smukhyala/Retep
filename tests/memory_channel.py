"""A Channel in memory, for tests of what reads and publishes through one.

    channel = MemoryChannel()
    channel.put("a.json", text)                   a file arrives, or is replaced
    channel.put("b.json", None, "It is a link.")  one that cannot be read
    channel.error = "iCloud is away."             every call raises ChannelError
    channel.hold()                                every call hangs until release()

What happened is in files, aside, results and projects. All calls may come from any thread.
"""

import threading

from retep.channel.base import Channel, ChannelError, Message


class MemoryChannel(Channel):
    """Holds messages and results in dicts, by name."""

    def __init__(self):
        self.files: dict[str, Message] = {}  # the inbox
        self.aside: dict[str, Message] = {}  # what set_aside moved
        self.results: dict[str, str] = {}
        self.published: list[str] = []  # the name of every publish, in order
        self.projects: list[str] | None = None  # None before the first publish_projects
        self.prepared = 0  # calls of prepare
        self.error: str | None = None
        self.held = threading.Event()  # set once a call hangs
        self._open = threading.Event()
        self._open.set()

    def put(self, name: str, text: str | None, problem: str | None = None) -> None:
        """Place a file in the inbox. Without text it cannot be read, because of problem."""
        self.files[name] = Message(name, text, problem)

    def hold(self) -> None:
        """Let every call hang."""
        self.held.clear()
        self._open.clear()

    def release(self) -> None:
        """Let calls go on, including those that hang."""
        self._open.set()

    def prepare(self) -> None:
        self._reach()
        self.prepared += 1

    def messages(self) -> list[Message]:
        self._reach()
        result = []
        for _, message in sorted(self.files.copy().items()):
            result.append(message)
        return result

    def remove(self, message: Message) -> None:
        self._reach()
        self._take(message)

    def set_aside(self, message: Message) -> None:
        self._reach()
        if self._take(message):
            self.aside[message.name] = message

    def publish(self, name: str, text: str) -> None:
        self._reach()
        self.results[name] = text
        self.published.append(name)

    def publish_projects(self, names: list[str]) -> None:
        self._reach()
        self.projects = list(names)

    def _reach(self) -> None:
        if not self._open.is_set():
            self.held.set()
            self._open.wait()
        if self.error is not None:
            raise ChannelError(self.error)

    def _take(self, message: Message) -> bool:
        """Remove a file unless another has replaced it since it was read."""
        if self.files.get(message.name) is not message:
            return False
        del self.files[message.name]
        return True
