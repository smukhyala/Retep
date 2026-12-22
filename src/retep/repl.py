"""Reads commands line by line. interface adds everything a terminal can show around them."""

import re
import shlex
import sys
from collections.abc import Callable

from retep import commands

# These end in the person's own words, in which an apostrophe is no quotation mark.
FREE_TEXT = ("run", "resume")


def run_prompt(
    read: Callable[[str], str] | None = None, extra: dict[str, Callable[[], None]] | None = None
) -> int:
    """Read commands until the user leaves, and return an exit code.

    read shows a message and returns one line. Without it, a terminal gets the interface, and
    other input is read as plain lines. extra holds commands that only the interface has.
    """
    if read is None:
        if sys.stdin.isatty() and sys.stdout.isatty():
            # Imported here so that other commands do not pay for loading it.
            from retep import interface

            return interface.Interface().run()
        read = _read_plain
    while True:
        try:
            line = read("retep> ")
        except KeyboardInterrupt:
            continue
        except EOFError:
            return 0
        try:
            words = split_line(line)
        except ValueError as error:
            print(f"Cannot read that line: {error}.", file=sys.stderr)
            continue
        if not words:
            continue
        if words[0] in ("/exit", "/quit", "exit", "quit"):
            return 0
        if words[0] in ("/help", "help"):
            for command in commands.COMMANDS.values():
                print(f"/{command.name:<10} {command.help}")
            for name in extra or {}:
                print(f"/{name:<10} Clear the screen and show the overview.")
            print("/exit       Leave. Retep and its jobs keep running.")
            continue
        name = words[0].removeprefix("/")
        try:
            if extra and name in extra:
                extra[name]()
            elif words[0].startswith("/") or name in commands.COMMANDS:
                commands.dispatch(name, words[1:])
            else:
                print("That is not a command. To give an agent a task:", file=sys.stderr)
                print("  /run <project> <task>     All commands: /help", file=sys.stderr)
        except KeyboardInterrupt:
            print()
        except Exception as error:
            # One failing command must not close the prompt.
            print(f"That command failed: {error!r}", file=sys.stderr)


def split_line(line: str) -> list[str]:
    """Split a line into the command and its arguments, as a shell would.

    The task of /run and the message of /resume are kept as they are typed, unless they are
    in quotation marks as a whole. A line copied from the shell may start with "retep".
    """
    line = re.sub(r"^\s*(uv run )?retep\s+", "", line).strip()
    pieces = line.split(None, 2)
    if not pieces or pieces[0].removeprefix("/") not in FREE_TEXT:
        return shlex.split(line)
    words = [pieces[0]]
    rest = line[len(pieces[0]) :].strip()
    # The project, which may be quoted, or the job. Options may come before it.
    while rest:
        match = re.match(r"""("[^"]*"|'[^']*'|\S+)(\s+|$)""", rest)
        word = match.group(1)
        rest = rest[match.end() :]
        words.extend(shlex.split(word) if word[0] in "\"'" else [word])
        if not word.startswith("--"):
            break
        if "=" not in word and word != "--follow" and rest:
            value, _, rest = rest.partition(" ")
            words.append(value)
    whole = re.match(r"""(["'])(.*)\1((?:\s+--\S.*)?)$""", rest, re.DOTALL)
    if whole and whole.group(1) not in whole.group(2):
        words.append(whole.group(2))
        words.extend(whole.group(3).split())
    elif rest:
        # Single spaces, so that joining the words again gives back the very same text.
        after_option = False
        for word in rest.split(" "):
            if word or not after_option:
                words.append(word)
                after_option = word.startswith("--")
    return words


def _read_plain(message: str) -> str:
    return input()
