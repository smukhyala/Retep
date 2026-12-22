"""What a channel is: a place that job files arrive in and results are published to."""

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class Message:
    """One file that arrived."""

    name: str  # the file's name, only for showing
    text: str | None  # None: it cannot be read yet, or never will be
    problem: str | None  # why text is None, one line


class ChannelError(RuntimeError):
    """The channel is unreachable. The message is one line to show."""


class EntryError(ChannelError):
    """Only one file or result cannot be dealt with. The channel itself may be fine."""


class Channel(ABC):
    """Carries messages in and results out. Every method may raise ChannelError, or hang.

    remove and set_aside take a Message that messages returned.
    """

    @abstractmethod
    def prepare(self) -> None:
        """Create what is missing, and prove that the channel can be written to."""

    @abstractmethod
    def messages(self) -> list[Message]:
        """Return what has arrived, sorted by name."""

    @abstractmethod
    def remove(self, message: Message) -> None:
        """Delete a message, but only if it is unchanged since it was read."""

    @abstractmethod
    def set_aside(self, message: Message) -> None:
        """Move a message that makes no sense out of the way, without deleting it."""

    @abstractmethod
    def publish(self, name: str, text: str) -> None:
        """Write a result, whole or not at all, replacing an earlier one of this name."""

    @abstractmethod
    def publish_projects(self, names: list[str]) -> None:
        """Write the list of projects that a job may name."""
