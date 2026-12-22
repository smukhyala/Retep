"""The one table of commands, used by both the shell and the prompt."""

from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class Command:
    """A command. run takes (args, as_json), prints, and returns an exit code."""

    name: str
    help: str
    run: Callable[[list[str], bool], int]


def run_status(args: list[str], as_json: bool) -> int:
    """Show the current state of projects."""
    raise NotImplementedError


COMMANDS: dict[str, Command] = {
    "status": Command("status", "Show the current state of projects.", run_status),
}
