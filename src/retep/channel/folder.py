"""A channel that is a folder, such as one in iCloud Drive.

It holds inbox/, inbox/unreadable/, results/ and projects.txt.
"""

from pathlib import Path

from retep.channel.base import Channel, Message


class FolderChannel(Channel):
    """The channel in a folder, which prepare creates if it is missing."""

    def __init__(self, folder: Path):
        """Use this folder. Nothing is touched before the first call."""
        raise NotImplementedError

    def prepare(self) -> None:
        """Create the folders, and prove that they can be written to."""
        raise NotImplementedError

    def messages(self) -> list[Message]:
        """Return the files in inbox/, sorted by name."""
        raise NotImplementedError

    def remove(self, message: Message) -> None:
        """Delete a file, but only if it is unchanged since it was read."""
        raise NotImplementedError

    def set_aside(self, message: Message) -> None:
        """Move a file into inbox/unreadable/, never over another."""
        raise NotImplementedError

    def publish(self, name: str, text: str) -> None:
        """Write results/<name>, whole or not at all."""
        raise NotImplementedError

    def publish_projects(self, names: list[str]) -> None:
        """Write projects.txt, one name on each line."""
        raise NotImplementedError
