"""Whether the tests that an agent names really ran and ended well, by what Retep recorded.

Everything here is strict: what cannot be told for sure confirms nothing.
"""

import re
from dataclasses import dataclass

from retep.agents.output import TEXT_LIMIT
from retep.models import JobEvent
from retep.redact import MASK
from retep.team import shelltext, testcommands
from retep.team.shelltext import Command, Line

# Before a command, these can end the shell well before it, or change what the shell does.
ENDS_SHELL = (
    "exit", "return", "exec", "logout", "bye", "eval", "trap", "alias", "function", "builtin", "command", "set",
    "setopt", "unsetopt", "shopt", "emulate", "enable", "disable", "hash", "autoload", "zmodload", "break", "kill",
)
# The files that a shell may read before a command.
HARMLESS_FILES = re.compile(r"(.*/)?(activate[^/]*|\.env[^/]*|\.cargo/env|nvm\.sh)")

# What the reviewer reads of a pass that is said, but not confirmed.
UNCONFIRMED = "The tests are said to pass, but Retep cannot confirm that."
SEEN = {
    "badly": "Did not end well",
    "unseen": "Retep did not see how these ended",
    "well": "Ended well",
}
NO_CODE = "No command was named that runs the project's code to test it."


@dataclass
class _Run:
    """One thing that an agent had a shell do."""

    text: str
    line: Line
    exit_code: int | None  # None if it is not known


def confirmed(commands: list[str], events: list[JobEvent]) -> bool:
    """Say whether the commands that an agent names show that the project's tests pass.

    testcommands knows which commands test something. The last run of each of those must be seen
    to have ended well, and one of them at least must run the project's code: checks of types,
    form or the build are welcome beside it, but alone they do not make work "tested". Any other
    command confirms nothing, and only takes the pass away if its last run ended badly.

    A command is the same one with or without what surrounds it, such as "uv run", a time limit,
    variables or redirections, but not with other arguments. _is_proven says what folders mean.
    """
    runs = _runs(events)
    is_confirmed = False
    for text in commands:
        if not text.strip():
            continue
        named = shelltext.read(text)
        if not named.commands:
            return False  # It cannot be read, so nobody knows what it was.
        tests = []
        for command in named.commands:
            kind = _kind(command)
            if kind is not None:
                tests.append(command)
            if kind == testcommands.RUNS_CODE:
                is_confirmed = True
        if not tests and _ended_badly(named, runs):
            return False
        if tests and (not named.is_plain or _is_incomplete(text)):
            return False
        for command in tests:
            if not _is_proven(command, runs):
                return False
    return is_confirmed


def how_it_ended(text: str, events: list[JobEvent]) -> str:
    """Say how the last run of a command that an agent names ended: "well", "badly" or "unseen".

    Of a line of several, only those that test something have to be seen, as in confirmed().
    """
    runs = _runs(events)
    named = shelltext.read(text)
    tests = _tests_in(named)
    if tests and named.is_plain and not _is_incomplete(text):
        is_proven = True
        for command in tests:
            if not _is_proven(command, runs):
                is_proven = False
        if is_proven:
            return "well"
    if named.commands and _ended_badly(named, runs):
        return "badly"
    return "unseen"


def names_a_test(text: str) -> bool:
    """Say whether a command that an agent names is a test, or cannot be read, so that it may be one."""
    named = shelltext.read(text)
    return not named.commands or _tests_in(named) != []


def runs_code(text: str) -> bool:
    """Say whether a command that an agent names runs the project's code, and does not only check it."""
    for command in shelltext.read(text).commands:
        if _kind(command) == testcommands.RUNS_CODE:
            return True
    return False


def what_was_seen(ran: list[dict]) -> str:
    """Return what to tell the reviewer of a pass that is not confirmed. ran is as Child.ran."""
    parts = [UNCONFIRMED]
    for ended, words in SEEN.items():
        commands = []
        for entry in ran:
            if entry["ended"] == ended and (entry["is_test"] or ended == "badly"):
                commands.append(f"`{entry['command']}`")
        if commands:
            parts.append(f"{words}: {', '.join(commands)}.")
    if not missing(ran):
        parts.append(NO_CODE)
    return " ".join(parts)


def missing(ran: list[dict]) -> list[dict]:
    """Return the commands in ran that take a pass away. What tests nothing does only if it failed."""
    found = []
    for entry in ran:
        if entry["ended"] == "badly" or (entry["is_test"] and entry["ended"] == "unseen"):
            found.append(entry)
    return found


def _runs(events: list[JobEvent]) -> list[_Run]:
    """Return the runs in the order they began, each with how it ended.

    Codex tells both in one event. Of Claude Code, a later command_end has the end.
    """
    runs = []
    by_id = {}
    for event in events:
        if event.kind == "command":
            run = _Run(event.text, shelltext.read(event.text), _exit_code(event))
            runs.append(run)
            if event.data.get("id") is not None:
                by_id[event.data["id"]] = run
        if event.kind == "command_end" and event.data.get("id") in by_id:
            by_id[event.data["id"]].exit_code = _exit_code(event)
    return runs


def _exit_code(event: JobEvent) -> int | None:
    code = event.data.get("exit_code")
    if type(code) is not int:
        return None
    return code


def _kind(command: Command) -> str | None:
    if command.is_inverted:
        return None  # It ends well if the tests fail.
    return testcommands.kind(command.core, command.around)


def _tests_in(named: Line) -> list[Command]:
    """Return the commands of a line that test something."""
    tests = []
    for command in named.commands:
        if _kind(command) is not None:
            tests.append(command)
    return tests


def _is_incomplete(text: str) -> bool:
    """Say whether a part of a command is missing, which could hide how it ended."""
    return MASK in text or len(text) >= TEXT_LIMIT


def _is_proven(command: Command, runs: list[_Run]) -> bool:
    """Say whether the last run of a command ended well.

    In two folders that are both known and differ, it is two commands, and the last run in each
    must have ended well. A run in a folder that is not known takes the place of all before it,
    because nothing shows that it was another one. A command that is named with a folder must
    have run there at least once.
    """
    last = None
    by_folder = {}
    folders = set()
    for run in runs:
        for place in _places(run, command):
            last = (run, place)
            folder = "" if place is None else run.line.commands[place].folder
            if folder == "":
                by_folder = {}
            by_folder[folder] = last
            folders.add(folder)
    if last is None or (command.folder and command.folder not in folders):
        return False
    # A run in a known folder takes the place of one where the folder is not known, too.
    if last is not by_folder.get(""):
        by_folder.pop("", None)
    for run, place in by_folder.values():
        if place is None or not _shows_good_end(run, place):
            return False
    return True


def _places(run: _Run, command: Command) -> list[int | None]:
    """Return where in a run a command stands. None stands for a run that cannot be read."""
    if not run.line.commands:
        if " ".join(command.core) in " ".join(run.text.split()):
            return [None]
        return []
    places = []
    for place, other in enumerate(run.line.commands):
        is_elsewhere = command.folder and other.folder and command.folder != other.folder
        if other.core == command.core and not is_elsewhere:
            places.append(place)
    return places


def _shows_good_end(run: _Run, place: int) -> bool:
    """Say whether the end of a run shows that the command at this place in it ended well."""
    if run.exit_code != 0 or not run.line.is_plain or _is_incomplete(run.text):
        return False
    if _kind(run.line.commands[place]) is None:
        return False  # Something around it keeps it from testing.
    for before in run.line.commands[:place]:
        if not _is_harmless(before):
            return False
    return True


def _is_harmless(before: Command) -> bool:
    """Say whether the command after this one runs, and as it stands there."""
    if not before.core:
        return not testcommands.runs_nothing(before.around)
    program = before.core[0]
    if "$" in program or program in ENDS_SHELL:
        return False
    if program in ("source", "."):
        return HARMLESS_FILES.fullmatch(before.core[-1]) is not None
    if program == "export":
        return not testcommands.runs_nothing(before.core)
    return True


def _ended_badly(named: Line, runs: list[_Run]) -> bool:
    """Say whether the last run of commands that test nothing is known to have ended badly."""
    wanted = []
    for command in named.commands:
        wanted.append((command.is_inverted, command.core))
    last = None
    for run in runs:
        there = []
        for command in run.line.commands:
            there.append((command.is_inverted, command.core))
        for place in range(len(there) - len(wanted) + 1):
            if there[place : place + len(wanted)] == wanted:
                last = run
    return last is not None and last.exit_code not in (0, None)
