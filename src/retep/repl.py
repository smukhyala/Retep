"""The interactive prompt."""

import shlex
import sys
from collections.abc import Callable

from prompt_toolkit import PromptSession

from retep import commands


def run_prompt(read: Callable[[str], str] | None = None) -> int:
    """Read slash commands until the user leaves, and return an exit code.

    read shows a message and returns one line. It defaults to a prompt_toolkit session.
    """
    if read is None:
        read = PromptSession().prompt
    print("Retep. Type /help for commands, /exit to leave.")
    while True:
        try:
            line = read("retep> ")
        except KeyboardInterrupt:
            continue
        except EOFError:
            return 0
        try:
            words = shlex.split(line)
        except ValueError as error:
            print(f"Cannot read that line: {error}.", file=sys.stderr)
            continue
        if not words:
            continue
        if words[0] in ("/exit", "/quit"):
            return 0
        if words[0] == "/help":
            for command in commands.COMMANDS.values():
                print(f"/{command.name:<10} {command.help}")
            continue
        if not words[0].startswith("/"):
            print(f"Commands start with a slash, as in /{words[0]}. See /help.", file=sys.stderr)
            continue
        try:
            commands.dispatch(words[0][1:], words[1:])
        except KeyboardInterrupt:
            print()
        except Exception as error:
            # One failing command must not close the prompt.
            print(f"That command failed: {error!r}", file=sys.stderr)
