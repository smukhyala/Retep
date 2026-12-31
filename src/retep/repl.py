"""Reads commands line by line. interface adds everything a terminal can show around them."""

import difflib
import re
import shlex
import sys
from collections.abc import Callable

from retep import commands

# These end in the person's own words, in which an apostrophe is no quotation mark. With
# each go its options, and whether they take a value.
FREE_TEXT = {
    "run": {
        "--profile": True, "--from": True, "--agent": True, "--model": True,
        "--limit": True, "--solo": False, "--follow": False, "--async": False, "--json": False,
    },
    "resume": {"--agent": True, "--after-reset": False, "--json": False},
    "remember": {"--everywhere": False, "--json": False},
}
WHOLE_TEXT = {"ask": {"--personal": False, "--json": False}, "skydive": {"--later": False, "--json": False}, "work": {"--json": False}, "later": {"--json": False}}
# After these, a goal is told in the person's own words, and a pasted list keeps its lines.
GOAL_WORDS = re.compile(r"(/?goals)\s+(add|edit|step)(?=\s|$)")
# With this, a note names no project, so all of it is one text.
EVERYWHERE = re.compile(r"/?remember\s+(?:.*\s)?--everywhere(?:\s|$)", re.DOTALL)
# An option's value at the end of a text: a plain word, or one quoted as a whole.
VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s"'\\]+)"""
# The one option that must never be lost: without it a job may edit. Phones and macOS may
# turn two hyphens into a dash.
PROFILE = re.compile(r"(?:^|\s)(?:-{1,2}|[\u2013\u2014])profile\b")
# What is quoted or escaped, or else an apostrophe inside or after a word, as in: Sam's
APOSTROPHE = re.compile(r"""\\.|"(?:\\.|[^"\\])*"|(?<=\w)'|'[^']*'""", re.DOTALL)
SHELL_WORD = r"""(?:\\.|"(?:\\.|[^"\\])*"|'[^']*'|[^\s"'\\])+"""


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
            words = [line] if _is_request(line) else split_line(line)
        except ValueError as error:
            print(f"Cannot read that line: {error}.", file=sys.stderr)
            continue
        if not words:
            continue
        if words[0] in ("/exit", "/quit", "exit", "quit"):
            return 0
        name = words[0].removeprefix("/")
        try:
            if _is_request(line):
                commands.request(_unquoted(line.strip()))
            elif extra and name in extra:
                extra[name]()
            elif extra and name == "daemon" and "run" in words[1:]:
                # Stopping that daemon would end the interface, which is the same process.
                print("In the interface: /daemon start. To see its log: retep daemon run, in a shell.")
            elif words[0].startswith("/") or name in commands.COMMANDS:
                commands.dispatch(name, words[1:])
            else:
                close = difflib.get_close_matches(name, commands.COMMANDS, n=1)
                hint = f" Did you mean /{close[0]}?" if close and len(words) < 3 else ""
                print(f"That is not a command.{hint}", file=sys.stderr)
                print("  Say more, in your own words, or give an agent a task: /run <project> <task>", file=sys.stderr)
                print("  All commands: /help", file=sys.stderr)
        except KeyboardInterrupt:
            print()
        except Exception as error:
            # One failing command must not close the prompt.
            print(f"That command failed: {error!r}", file=sys.stderr)


def _is_request(line: str) -> bool:
    """Say whether a line is in the person's own words, rather than a command or a slip in one."""
    said = re.sub(r"^\s*(uv run )?retep\s+", "", line).strip()
    words = _unquoted(said).split()
    if len(words) < 2 or said.startswith("/"):
        return False
    if said.startswith(('"', "'")) and said != _unquoted(said):
        return True
    if words[0] in commands.COMMANDS:
        # "status of my app?" is a question. A task or a note may end like one.
        return said.endswith("?") and words[0] not in (*FREE_TEXT, *WHOLE_TEXT) and GOAL_WORDS.match(said) is None and words[1] not in ("add", "find")
    return len(words) > 2 or not difflib.get_close_matches(words[0], commands.COMMANDS, n=1)


def split_line(line: str) -> list[str]:
    """Split a line into the command and its arguments, as a shell would.

    The task of /run and the message of /resume are kept exactly as typed, as one argument.
    Options are read only before and after them, never in their middle. Quotation marks
    around the whole text are dropped, and then nothing in it is an option. A line copied
    from the shell may start with "retep".
    """
    line = re.sub(r"^\s*(uv run )?retep\s+", "", line).strip()
    command = re.match(r"\S*", line).group()
    goal = GOAL_WORDS.match(line)
    if goal is not None:
        words = [goal.group(1), goal.group(2)]
        options = {"--json": False}
        rest = _take_options(line[goal.end() :].lstrip(), options, words)
        text, after = _split_end(rest, options)
        named = re.fullmatch(r"""(?:\S+\s+)(["']).*\1""", text, re.DOTALL)
        if goal.group(2) == "add":
            text = _unquoted(text)
        elif text.startswith(("'", '"')) or named:
            # The name of the goal, quoted, or a word of it before quoted words.
            name, text = _take_word(text)
            words.append(name)
            text = _unquoted(text)
        if text:
            words.append(text)
        _take_options(after, options, words)
        return words
    if command.removeprefix("/") in WHOLE_TEXT or EVERYWHERE.match(line):
        # All that follows is one text, which may hold an apostrophe.
        options = WHOLE_TEXT.get(command.removeprefix("/"), FREE_TEXT["remember"])
        words = [command]
        text, after = _split_end(_take_options(line[len(command) :].lstrip(), options, words), options)
        _take_options(after, options, words)
        text = _unquoted(text)
        if text:
            words.append(text)
        return words
    options = FREE_TEXT.get(command.removeprefix("/"))
    if options is None:
        return shlex.split(APOSTROPHE.sub(_as_a_letter, line))
    words = [command]
    rest = line[len(command) :].lstrip()
    # Options may stand on both sides of the project or job.
    rest = _take_options(rest, options, words)
    if rest:
        name, rest = _take_word(rest)
        words.append(name)
        rest = _take_options(rest, options, words)
    text, after = _split_end(rest, options)
    literal = False
    if text:
        quoted = re.fullmatch(r"""(["'])(.*)\1""", text, re.DOTALL)
        if quoted and quoted.group(1) not in quoted.group(2):
            text = quoted.group(2)
            literal = text.startswith("--")
        else:
            _refuse_unclear(text, options)
    _take_options(after, options, words)
    if literal:
        words.append("--")
    if text:
        words.append(text)
    return words


def _unquoted(text: str) -> str:
    """Drop quotation marks around the whole text."""
    quoted = re.fullmatch(r"""(["'])(.*)\1""", text, re.DOTALL)
    if quoted and quoted.group(1) not in quoted.group(2):
        return quoted.group(2)
    return text


def _as_a_letter(match: re.Match) -> str:
    """Escape a lone apostrophe, which is a letter here. What is quoted stays as it is."""
    return "\\'" if match.group() == "'" else match.group()


def _take_options(rest: str, options: dict[str, bool], words: list[str]) -> str:
    """Move the options at the start of rest to words, and return what follows them."""
    while True:
        match = re.match(r"(--[\w-]+)(=|\s+|$)", rest)
        if match is None or match.group(1) not in options:
            return rest
        name = match.group(1)
        after = rest[match.end() :]
        if not options[name]:
            if match.group(2) == "=":
                return rest
            words.append(name)
        elif match.group(2) == "=" and after[:1].strip():
            value, after = _take_word(after)
            words.append(f"{name}={value}")
        elif after and not after.startswith("--") and match.group(2) != "=":
            value, after = _take_word(after)
            words.extend([name, value])
        else:
            # Its value is missing, which the command itself explains.
            words.append(name)
        rest = after


def _take_word(rest: str) -> tuple[str, str]:
    """Return the first word by the shell's rules for quoting, and what follows it."""
    match = re.match(SHELL_WORD + r"(?=\s|$)", rest)
    if match is None:
        raise ValueError("No closing quotation")
    return shlex.split(match.group())[0], rest[match.end() :].lstrip()


def _split_end(rest: str, options: dict[str, bool]) -> tuple[str, str]:
    """Split rest into the free text and the unbroken run of options that ends it."""
    choices = []
    for name, has_value in options.items():
        choices.append(re.escape(name) + (rf"(?:=|\s+){VALUE}" if has_value else ""))
    run = re.search(rf"(?:(?:^|(?<!\s)\s+)(?:{'|'.join(choices)}))+$", rest)
    if run is None:
        return rest, ""
    return rest[: run.start()], run.group().lstrip()


def _refuse_unclear(text: str, options: dict[str, bool]) -> None:
    """Stop at what may be meant as an option: a slip must not start an editing job."""
    if "--profile" in options and PROFILE.search(text):
        raise ValueError(
            "--profile must come first or last, with read, edit or edit+network. If it belongs"
            " to the task, put the whole task in quotation marks"
        )
    for word in re.findall(r"(?:^|\s)(--[\w-]+)", text):
        close = difflib.get_close_matches(word, options, n=1, cutoff=0.75)
        if word not in options and close:
            raise ValueError(
                f"there is no option {word}, but there is {close[0]}. If it belongs to the"
                " text, put the whole text in quotation marks"
            )


def _read_plain(message: str) -> str:
    return input()
