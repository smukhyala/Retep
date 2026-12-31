"""Completes commands, projects, jobs and options while they are typed.

It only reads what livestate last heard, so typing never waits for the daemon.
"""

import os
import re
import shlex
import time
from collections.abc import Iterable

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document

from retep import commands, guide, jobcommands
from retep.livestate import LiveState
from retep.render import clean, first_line, job_state

# Commands that only the interface has.
OWN_COMMANDS = {
    "home": "Clear the screen and show the overview.",
    "quit": "Leave. Retep and its jobs keep running.",
    "exit": "The same as /quit.",
}
SUBCOMMANDS = {
    "guide": [*guide.TOPICS, "all"],
    "folders": ["add", "skip", "remove"],
    "connect": ["canvas", "google", "granola", "school"],
    "projects": ["add", "relink", "allow", "disallow", "check"],
    "banner": ["off"],
    "calendar": ["day", "week", "all"],
    "status": ["yesterday", "projects", "project"],
    "agents": ["stop"],
    "daemon": ["start", "stop", "restart", "run", "install", "uninstall"],
    "inbox": ["on", "off"],
    "awake": ["on", "off"],
    "eli5": ["on", "off"],
    "notify": ["on", "off", "test", "evening"],
    "context": ["setup"],
    "sessions": ["find"],
    "do": ["1", "2", "3"],
    "jobs": ["copies"],
    "night": ["start", "stop"],
    "quiet": ["park"],
    "later": ["note", "done"],
    "todo": ["all", "add", "complete", "assign", "delete", "move", "run", "done", "week", "read", "reopen", "auto", "block", "unblock"],
    "goals": ["all", "add", "done", "log", "step", "edit", "drop", "open", "undo"],
    "harvest": ["mail", "note"],
    "skydive": ["next"],
    "help": list(commands.COMMANDS),
}
# What can follow those, by all the words before it.
THEN = {
    ("connect", "canvas"): ["off"],
    ("connect", "google"): ["add", "off"],
    ("connect", "granola"): ["off"],
    ("status", "projects"): ["all"],
    ("notify", "evening"): ["19", "21", "off"],
    ("context", "setup"): ["off"],
    ("todo", "assign"): ["date"],
    ("todo", "auto"): ["mail", "granola", "jobs"],
    ("todo", "auto", "mail"): ["on", "off"],
    ("todo", "auto", "granola"): ["on", "off"],
    ("todo", "auto", "jobs"): ["on", "off"],
}
# Each option of a command, with the values it can take. None marks a value of any kind.
OPTIONS = {
    "status": {"--refresh": [], "--explain": []},
    "run": {
        "--profile": ["read", "edit", "edit+network"],
        "--agent": ["codex", "claude"],
        "--solo": [],
        "--limit": ["300k", "500k"],
        "--from": None,
        "--model": None,
        "--follow": [],
        "--async": [],
    },
    "skydive": {"--later": []},
    "night": {"--until": ["6", "7", "8"], "--limit": ["300k", "500k"]},
    "ask": {"--personal": []},
    "review": {"--diff": []},
    "handoff": {"--to": ["codex", "claude"], "--show": []},
    "remember": {"--everywhere": []},
    "assignments": {"--refresh": []},
    "agents": {"--force": []},
    "connect": {"--mail-only": []},
    "calendar": {"--refresh": []},
    "mail": {"--all": [], "--refresh": []},
    "sessions": {"--days": ["90", "365"]},
    "logs": {"--follow": [], "--raw": []},
    "resume": {"--agent": ["codex", "claude"], "--after-reset": []},
    "projects": {"--setup": None, "--no-setup": []},
}
NAMED_PROJECT = ("relink", "allow", "disallow", "check")
TAKES_FOLDER = {"folders": ("add", "skip", "remove"), "projects": ("add",), "connect": ("school",)}


class RetepCompleter(Completer):
    """Offers what can come next on the line."""

    def __init__(self, state: LiveState):
        self.state = state

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        """Yield what fits the word before the cursor."""
        folder = re.fullmatch(r"\s*/?(\w+)\s+(\w+)\s+(.*)", document.text_before_cursor)
        if folder and folder.group(2) in TAKES_FOLDER.get(folder.group(1), ()):
            yield from _folders(folder.group(3))
            return
        words = re.split(r"\s+", document.text_before_cursor.lstrip())
        typed = words[-1]
        if len(words) == 1:
            if typed.startswith("/"):
                yield from _commands(typed)
            return
        command = words[0].removeprefix("/")
        before = words[1:-1]
        if typed.startswith("-"):
            yield from _matching(typed, _options(command, before))
            return
        values = _values(command, before)
        if values is not None:
            yield from _matching(typed, values)
        elif not before:
            yield from _matching(typed, SUBCOMMANDS.get(command, []))
            if command in ("run", "github", "handoff", "remember", "context", "sessions", "jobs", "projects", "back", "scoreboard"):
                yield from self._projects(typed)
            if command in jobcommands.STATES_FOR:
                yield from self._jobs(typed, command)
        elif (command, *before) in THEN:
            yield from _matching(typed, THEN[(command, *before)])
        elif (command == "projects" and len(before) == 1 and before[0] in NAMED_PROJECT) or (command, *before) == ("quiet", "park"):
            yield from self._projects(typed)
        elif command == "status" and before[0] == "project":
            if len(before) == 1:
                yield from self._projects(typed)
            else:
                yield from _matching(typed, commands.MARKS)

    def _projects(self, typed: str) -> Iterable[Completion]:
        wanted = typed.lstrip("'\"").casefold()
        for name in self.state.projects():
            # A name with a control character could not be typed as it is shown.
            if clean(name) == name and name.casefold().startswith(wanted):
                yield Completion(shlex.quote(name), -len(typed), display=name)

    def _jobs(self, typed: str, command: str) -> Iterable[Completion]:
        for job in self.state.jobs():
            if not jobcommands.fits(command, job):
                continue
            job_id = clean(job["id"])
            if job_id.startswith(typed):
                about = [clean(job["project_name"]), job_state(job, time.time())]
                about.append(first_line(job["prompt"], 40))
                yield Completion(job_id, -len(typed), display_meta=" · ".join(about))


def _commands(typed: str) -> Iterable[Completion]:
    for command in commands.COMMANDS.values():
        if command.name.startswith(typed[1:]):
            yield Completion("/" + command.name, -len(typed), display_meta=command.help)
    for name, help_text in OWN_COMMANDS.items():
        if name.startswith(typed[1:]):
            yield Completion("/" + name, -len(typed), display_meta=help_text)


def _folders(typed: str) -> Iterable[Completion]:
    """Offer the folders that continue a path. The path may have spaces, plain or quoted."""
    plain = typed.lstrip("'\"").replace("\\ ", " ")
    if typed.startswith(("'", '"')):
        # A quoted folder that was completed, and now goes on.
        try:
            plain = "".join(shlex.split(typed))
        except ValueError:
            pass  # The quotation mark is still open.
    if plain == "~":
        yield Completion("~/", -len(typed))
        return
    if not plain.startswith(("~/", "/")):
        return
    above, _, start = plain.rpartition("/")
    names = []
    try:
        with os.scandir(os.path.expanduser(above + "/")) as entries:
            for entry in entries:
                hidden = entry.name.startswith(".") and not start.startswith(".")
                if entry.name.casefold().startswith(start.casefold()) and not hidden:
                    if entry.is_dir() and clean(entry.name) == entry.name:
                        names.append(entry.name)
    except OSError:
        return
    for name in sorted(names, key=str.casefold):
        yield Completion(_quoted(f"{above}/{name}"), -len(typed), display=name + "/")


def _quoted(path: str) -> str:
    """Quote a path only if it needs that. The daemon's side expands the "~" itself."""
    if re.fullmatch(r"[\w@%+=:,./~-]+", path):
        return path
    return shlex.quote(path)


def _options(command: str, before: list[str]) -> list[str]:
    """Return the command's options that are not on the line yet."""
    names = []
    for name in OPTIONS.get(command, {}):
        if name not in before:
            names.append(name)
    return names


def _values(command: str, before: list[str]) -> list[str] | None:
    """Return the values for the option just typed, or None if a value is not what comes next."""
    if not before or before[-1] not in OPTIONS.get(command, {}):
        return None
    values = OPTIONS[command][before[-1]]
    if values is None:
        return []
    return values or None


def _matching(typed: str, choices: list[str]) -> Iterable[Completion]:
    for choice in choices:
        if choice.startswith(typed):
            yield Completion(choice, -len(typed))
