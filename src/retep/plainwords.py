"""Requests in the person's own words, for which there is no command.

A model answers them from what Retep knows, and may suggest commands. Those that only show
something are run at once. Those that change something are shown first, and run after Enter.
What a stranger wrote, such as the subject of a mail, is among the facts, so only commands
listed here can be suggested, and what may reach an agent has to be in the person's own words.
"""

import re
import sys

from rich.console import Console
from rich.text import Text

from retep import client, goalwords, jobcommands
from retep.render import clean

TIMEOUT = 150
MOST_COMMANDS = 10
VIEWS = (
    "today", "week", "status", "status yesterday", "calendar", "mail", "assignments", "goals", "todo", "todo all",
    "todo week", "usage", "agents", "jobs", "projects", "github", "school", "notes",
)
# How each begins, what follows, and what it does, as the model is told.
CHANGES = (
    ("goals done", "<goal> [<YYYY-MM-DD>]", "log a day of a habit, or one more of what a goal counts"),
    ("goals log", "<goal> <number> [<YYYY-MM-DD>]", "log a number"),
    ("goals add", "<words>", "a new goal, such as Swim 3x a week, or Read 20 books by 2027-12-31"),
    ("goals step", "<goal> <words>", "add a step to a goal"),
    ("goals edit", "<goal> <words>", "say a goal anew"),
    ("goals drop", "<goal>", "take a goal off the list"),
    ("todo add", "<text>", "a new to-do"),
    ("todo complete", "<words of its title>", "tick a to-do off"),
    ("todo assign date", "<words of its title> <YYYY-MM-DD>", "give a to-do another day"),
    ("later", "<what> [<YYYY-MM-DD> [<HH:MM>]]", "a reminder for the person at that time, or without one a note to themselves"),
    ("remember", "<project> <note>", "a note for every agent that works there"),
    ("run", "<project> <task>", "have agents do a task in a project"),
)
# This shows something too, about the project that the person named.
BACK = "back "
# These reach an agent, or can.
FOR_AGENTS = ("run", "remember", "todo add")
# After these commands, words that are none of theirs are a request about what they show.
ABOUT = (
    "today", "week", "status", "goals", "todo", "calendar", "mail", "assignments", "projects", "jobs", "usage",
    "agents", "github", "school", "notes", "sessions", "review", "last", "triage",
)
QUESTION = (
    "what", "what's", "whats", "which", "when", "how", "how's", "why", "who", "where", "am", "is", "are", "do", "did",
    "does", "can", "could", "should", "have", "has", "will", "was", "were",
)
FEWEST = 3  # words of a request that has no quotation marks


def meant(name: str, args: list[str]) -> str | None:
    """Return the request that follows a command, or None if it is an ordinary use of the command.

    What is in quotation marks is a request, unless it names something of the person's.
    """
    if name not in ABOUT or not args:
        return None
    text = " ".join(args).strip()
    quoted = re.fullmatch(r"[“”\"](.+)[“”\"]", text)
    is_quoted = quoted is not None or (len(args) == 1 and len(text.split()) > 1)
    if quoted is not None:
        text = quoted.group(1).strip()
    if not is_quoted:
        words = text.split()
        if len(words) < FEWEST or words[0].casefold() not in QUESTION:
            return None
    return None if _is_a_name(name, text) else text


def _is_a_name(name: str, text: str) -> bool:
    daemon = client.Client()
    if name == "goals":
        return bool(goalwords.find(daemon.get("/goals?all=1")["goals"], text.split()))
    for project in daemon.get("/projects")["projects"]:
        if project["name"].casefold() == text.casefold():
            return True
    return False


def told() -> str:
    """List for the model the commands that it may suggest."""
    lines = [
        "To show something: " + ", ".join(VIEWS),
        "To tell where they were in a project they left: back <project>",
        "To change something:",
    ]
    for start, rest, what in CHANGES:
        lines.append(f"{start} {rest}: {what}")
    return "\n".join(lines)


def allowed(command: str, said: str) -> bool:
    """Say whether a suggested command is one of those listed, and says nothing to an agent that the person did not."""
    if command in VIEWS:
        return True
    if not command.isprintable() or re.search(r"(?:^|\s)(?:--|[\u2013\u2014])", command):
        return False
    if command.startswith(BACK):
        return bool(_words(command[len(BACK) :])) and _words(command[len(BACK) :]) <= _words(said)
    for start, _, _ in CHANGES:
        if command.startswith(start + " ") and command[len(start) :].strip():
            return start not in FOR_AGENTS or _words(command[len(start) :]) <= _words(said)
    return False


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


def run_request(text: str, about: str | None, as_json: bool) -> int:
    """Have a model answer a request, and offer the commands it suggests."""
    from retep import askcommand, commands  # They import this module.

    if sys.stderr.isatty():
        what = "your goals" if about == "goals" else "your projects, day, to-dos and goals"
        print(f"Asking Codex, with facts about {what}…", file=sys.stderr)
    daemon = client.Client()
    if about != "goals":
        commands.fresh_status(daemon)
    answer = daemon.post("/request", {"text": text, "about": about}, timeout=TIMEOUT)
    if as_json:
        commands._print_json(answer)
        return 0 if answer["error"] is None else 1
    if answer["error"] is not None:
        commands._complain(f"No answer: {answer['error']}")
        return 1
    views = []
    changes = []
    for command in answer["commands"][:MOST_COMMANDS]:
        if allowed(command, text):
            (views if command in VIEWS or command.startswith(BACK) else changes).append(command)
    if answer["statements"] or not (views or changes):
        Console().print(askcommand.render_answer(answer, True))
    code = 0
    for command in views:
        code = max(code, _run(command))
    if changes:
        code = max(code, _offer(changes))
    return code


def _offer(changes: list[str]) -> int:
    """Show what would be changed, and do it after a yes."""
    can_ask = jobcommands._has_terminal()
    console = Console()
    print()
    for command in changes:
        console.print(Text(("  " if can_ask else "  retep ") + clean(command)))
    if not can_ask:
        return 0
    try:
        answer = input("Enter does it, n does not: " if len(changes) == 1 else f"Enter does all {len(changes)}, n does none: ")
    except (EOFError, KeyboardInterrupt):
        print()
        answer = "n"
    if answer.strip().casefold() not in ("", "y", "yes"):
        print("Nothing was changed.")
        return 0
    code = 0
    for command in changes:
        code = max(code, _run(command))
    return code


def _run(command: str) -> int:
    from retep import commands, repl

    try:
        words = repl.split_line(command)
    except ValueError as error:
        print(f"Cannot read that line: {error}.", file=sys.stderr)
        return 2
    return commands.dispatch(words[0], words[1:])
