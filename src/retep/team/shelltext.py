"""Reads what a shell was given: its commands, and whether its end tells how each of them ended.

This knows words, quotes, comments, redirections, and what joins commands. A line with anything
else that could run a command, or hide how one ended, such as brackets, is not plain.
"""

import re
from dataclasses import dataclass, field

SHELLS = ("sh", "bash", "zsh")
# The option by which a shell runs a text, such as -lc. With "n" in it, it would run nothing.
RUN_TEXT = re.compile(r"-[lieux]*c")
REDIRECTION = re.compile(r"&>>?|<<<|<<-?|<>|<&|>>?[|&!]?|<")
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
# What can stand before a command in a loop or a choice, which does not end as the command does.
KEYWORDS = ("if", "then", "elif", "else", "while", "until", "do", "coproc")
MOST_SHELLS = 5  # inside each other

# What runs the command behind it and ends as that does, with its options: those that stand alone,
# and those with a value. With any other option it is taken for a command of its own.
WRAPPERS = {
    ("time",): (("-p",), ()),
    ("noglob",): ((), ()),
    ("env",): (("-i", "-"), ("-u",)),
    ("nice",): ((), ("-n",)),
    ("nohup",): ((), ()),
    ("caffeinate",): (("-i", "-s", "-d", "-m"), ()),
    ("timeout",): (("--foreground", "--preserve-status", "-v", "--verbose"), ("-k", "--kill-after", "-s", "--signal")),
    ("gtimeout",): (("--foreground", "--preserve-status", "-v", "--verbose"), ("-k", "--kill-after", "-s", "--signal")),
    ("xcrun",): ((), ("--sdk", "--toolchain")),
    ("arch",): (("-arm64", "-x86_64"), ()),
    ("uv", "run"): (
        ("--frozen", "--locked", "--no-sync", "--isolated", "--active", "--all-extras", "--all-groups", "--all-packages",
         "--dev", "--no-dev", "--no-project", "--exact", "--offline", "-q", "--quiet", "-v", "--verbose"),
        ("-p", "--python", "--with", "--with-editable", "--with-requirements", "--extra", "--group", "--only-group",
         "--directory", "--project", "--package", "--env-file"),
    ),
    ("uvx",): ((), ("--with", "--from", "-p", "--python")),
    ("uv", "tool", "run"): ((), ("--with", "--from", "-p", "--python")),
    ("coverage", "run"): (
        ("-a", "--append", "--branch", "-p", "--parallel-mode"),
        ("--source", "--omit", "--include", "--rcfile", "--data-file", "--context"),
    ),
    ("conda", "run"): (("--no-capture-output", "--live-stream"), ("-n", "--name", "-p", "--prefix")),
    ("poetry", "run"): ((), ()),
    ("pipenv", "run"): ((), ()),
    ("pdm", "run"): ((), ()),
    ("rye", "run"): ((), ()),
    ("npx",): (("-y", "--yes", "--no-install", "--no"), ()),
    ("npm", "exec"): (("-y", "--yes", "--no"), ()),
    ("bunx",): (("--bun",), ()),
    ("pnpm", "exec"): ((), ()),
    ("pnpm", "dlx"): ((), ()),
    ("yarn", "exec"): ((), ()),
    ("bundle", "exec"): ((), ()),
}
TAKES_MODULE = (("uv", "run"), ("coverage", "run"))  # with -m, as Python does
TIMED = ("timeout", "gtimeout")  # Before the command comes how long it may take.
PYTHON = re.compile(r"python(3(\.\d+)?)?")
# Without -O, with which nothing is asserted.
PYTHON_ALONE = ("-u", "-B", "-I", "-E", "-s", "-P")
PYTHON_VALUE = ("-X", "-W")
# Where the programs of a project's own environment are.
OWN_PROGRAMS = re.compile(r"(?:.*/)?(?:\.?venv/bin|node_modules/\.bin)/([^/]+)")


@dataclass
class Command:
    """One command of a line, without its redirections."""

    core: list[str]  # its words without what is around it, such as "uv run"
    around: list[str] = field(default_factory=list)
    is_inverted: bool = False  # by "!"
    folder: str = ""  # where the line went before it, or empty if it stayed


@dataclass
class Line:
    """What a shell was given."""

    commands: list[Command]  # empty if it cannot be read
    # True: if the whole ends well, then so did each command, because "&&" alone joins them.
    is_plain: bool


def read(text: str, depth: int = 0) -> Line:
    """Return the commands in a text, also those that a shell in it is told to run."""
    split, is_plain = _split(text)
    commands = []
    folder = ""
    for words in split:
        while words and words[0] in KEYWORDS:
            is_plain = False
            words = words[1:]
        command = unwrapped(words)
        command.folder = folder
        core = command.core
        if core and core[0] == "[[":
            is_plain = False  # "&&" is something else in there.
        if len(core) == 2 and core[0] == "cd" and not command.is_inverted:
            folder = core[1] if folder == "" else f"{folder}/{core[1]}"
        inside = _text_for_shell(core)
        if inside is None or depth == MOST_SHELLS:
            commands.append(command)
            continue
        line = read(inside, depth + 1)
        if not line.is_plain or not line.commands:
            is_plain = False
        for inner in line.commands:
            inner.around = command.around + inner.around
            inner.is_inverted = inner.is_inverted != command.is_inverted
            if command.folder:
                inner.folder = f"{command.folder}/{inner.folder}".rstrip("/")
            commands.append(inner)
    return Line(commands, is_plain)


def unwrapped(words: list[str]) -> Command:
    """Return the command in these words, apart from what only surrounds it."""
    around = []
    is_inverted = False
    while words:
        count = 0
        if words[0] == "!":
            is_inverted = not is_inverted
            words = words[1:]
            continue
        if ASSIGNMENT.match(words[0]):
            count = 1
        elif PYTHON.fullmatch(words[0].rpartition("/")[2]):
            count = _module_at(words)
        else:
            count = _wrapped_at(words)
        if count == 0:
            break
        around.extend(words[:count])
        words = words[count:]
    core = list(words)
    if core:
        own = OWN_PROGRAMS.fullmatch(core[0])
        if own is not None:
            core[0] = own[1]
    return Command(core, around, is_inverted)


def _module_at(words: list[str]) -> int:
    """Return where in "python -m module" the module stands, or 0 in any other command."""
    place = _after_options(words, 1, PYTHON_ALONE, PYTHON_VALUE)
    if place is None or place + 1 >= len(words) or words[place] != "-m":
        return 0
    return place + 1


def _wrapped_at(words: list[str]) -> int:
    """Return where the command stands that these words run, or 0 if they are the command."""
    program = [words[0].rpartition("/")[2]]
    for wrapper, (alone, with_value) in WRAPPERS.items():
        if tuple(program + words[1 : len(wrapper)]) != wrapper:
            continue
        place = _after_options(words, len(wrapper), alone, with_value)
        if place is not None and wrapper[0] in TIMED:
            place += 1
        if place is None or place >= len(words):
            return 0
        if words[place] in ("-m", "--module") and wrapper in TAKES_MODULE and place + 1 < len(words):
            place += 1
        if words[place].startswith("-"):
            return 0
        return place
    return 0


def _after_options(words: list[str], place: int, alone: tuple, with_value: tuple) -> int | None:
    """Return the place behind the options. An unknown one, or -m, is not passed."""
    while place < len(words) and words[place].startswith("-"):
        name, equals, _ = words[place].partition("=")
        if words[place] == "--":
            return place + 1
        if name in with_value:
            place += 1 if equals else 2
        elif name in alone:
            place += 1
        else:
            return place
    return place


def _text_for_shell(core: list[str]) -> str | None:
    """Return what a shell is told to run, as in "/bin/zsh -lc '…'", or None."""
    if len(core) != 3 or core[0].rpartition("/")[2] not in SHELLS:
        return None
    if RUN_TEXT.fullmatch(core[1]) is None:
        return None
    return core[2]


def _split(text: str) -> tuple[list[list[str]], bool]:
    """Return the words of each command, and whether the line is plain.

    Without the end of a quote there are no commands.
    """
    commands = []
    joins = []  # what stands after each command
    words = []
    word = None  # the one being read
    is_target = False  # whether the next word is where a redirection leads
    is_plain = True
    place = 0
    # The end of the line ends the last word and command as a newline does.
    text += "\n"
    while place < len(text):
        character = text[place]
        after = text[place + 1 : place + 2]
        redirection = None
        if character in "<>" or (character == "&" and after == ">"):
            redirection = REDIRECTION.match(text, place)
        if character == "\\":
            if after != "\n":
                word = (word or "") + after
            elif place + 2 == len(text):
                place -= 1  # The newline is the one added above.
            place += 2
            continue
        if character in "'\"":
            end = _quote_end(text, place)
            if end is None:
                return [], False
            inside = text[place + 1 : end]
            if (word or "").endswith("$"):
                is_plain = False  # In $'…' a quote can stand inside.
            if character == '"':
                # What is run or chosen in there can have quotes of its own.
                if "$(" in inside or "${" in inside or "`" in inside:
                    is_plain = False
                inside = re.sub(r'\\(["\\$`])', r"\1", inside)
            word = (word or "") + inside
            place = end + 1
            continue
        if character == "#" and word is None:
            while text[place] != "\n":
                place += 1
            continue
        if redirection is None and character not in " \t\n;|&(){}`":
            word = (word or "") + character
            place += 1
            continue
        # Here a word ends, and is_number tells of the 2 in "2>".
        is_number = redirection is not None and word is not None and word.isascii() and word.isdigit()
        if word is not None and not is_number:
            if not is_target:
                words.append(word)
            is_target = False
        word = None
        if redirection is not None:
            if redirection[0].startswith("<<") and redirection[0] != "<<<":
                is_plain = False
            is_target = True
            place = redirection.end()
            continue
        if character in " \t":
            place += 1
            continue
        # What stands in brackets is a command of its own, or is taken for one: not plain anyway.
        join = character
        if after == character and character in "|&":
            join += after
        place += len(join)
        if is_target:
            is_plain = False  # A redirection to nowhere.
            is_target = False
        # An empty line, or a new one after "&&", joins nothing.
        if words:
            commands.append(words)
            joins.append(join)
        elif join != "\n":
            is_plain = False
        words = []
    if joins and joins[-1] in (";", "\n"):
        joins.pop()
    for join in joins:
        if join != "&&":
            is_plain = False
    return commands, is_plain


def _quote_end(text: str, start: int) -> int | None:
    """Return where the quote that begins at start ends, or None."""
    place = start + 1
    while place < len(text):
        if text[place] == "\\" and text[start] == '"':
            place += 1
        elif text[place] == text[start]:
            return place
        place += 1
    return None
