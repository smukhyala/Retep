"""The agent that plans: it leaves a task whole, or splits it into pieces."""

import posixpath
import unicodedata

from retep.agents.base import strict_object
from retep.team.base import (
    MOST_PIECES,
    TOGETHER,
    Brief,
    Role,
    compose,
    register,
    text_in,
    texts_in,
)

SIZES = ["small", "team"]

OPENING = """You plan a task for a team of agents. Do not do the work. Read what you need of the project, and
return the plan."""
RULES = f"""Prefer "small". Use "team" only if the pieces are truly independent.
- "small" has exactly one piece, the whole task. One worker does it, and one agent checks it.
- "team" has 2 to {MOST_PIECES} pieces. Each has a worker with a copy of the project of its own, who sees
  nothing of what the others do at the same time. Then the work is combined, tested and reviewed.
{TOGETHER}

Return in result:
- size: "small" or "team".
- done_when: what must be true for the task to be done. Each is one sentence that can be checked.
- pieces: numbered from 1 in the order you list them, each with
  - title: a few words.
  - task: all that its worker has to know, for it sees only this, the person's words and done_when.
  - doing: a few words that say what is being done, such as "fixing the export".
  - eli5: one or two sentences for the person, in the simple words described above.
  - files: the files it will probably change, as paths from the project's folder, without patterns.
    Pieces that name the same file are done one after another.
  - after: the numbers of the pieces that must be finished first, or an empty list."""


class Orchestrator(Role):
    """Reads the project and returns the plan."""

    name = "orchestrator"
    title = "Orchestrator"
    only_reads = True
    needs_setup = False
    keeps_changes = False

    def result_schema(self) -> dict:
        """Return the schema of a plan."""
        texts = {"type": "array", "items": {"type": "string"}}
        piece = strict_object(
            {
                "title": {"type": "string"},
                "task": {"type": "string"},
                "doing": {"type": "string"},
                "eli5": {"type": "string"},
                "files": texts,
                "after": {"type": "array", "items": {"type": "integer"}},
            }
        )
        return strict_object(
            {
                "size": {"type": "string", "enum": SIZES},
                "done_when": texts,
                "pieces": {"type": "array", "items": piece},
            }
        )

    def read(self, result: dict | None, pieces: int = MOST_PIECES) -> dict | None:
        """Return the plan, in which pieces that share a file wait for each other."""
        if type(result) is not dict or result.get("size") not in SIZES:
            return None
        done_when = texts_in(result, "done_when")
        listed = result.get("pieces")
        if done_when is None or type(listed) is not list or not 1 <= len(listed) <= pieces:
            return None
        if result["size"] == "small" and len(listed) != 1:
            return None
        plan = []
        named = []  # The files as they were named, because the plan leaves some out.
        for number, item in enumerate(listed, start=1):
            piece = _read_piece(item, number, len(listed))
            if piece is None:
                return None
            plan.append(piece)
            named.append(texts_in(item, "files"))
        for number in range(1, len(plan) + 1):
            if number in _needed(plan, number):
                return None  # They wait for each other in a circle.
        _keep_apart(plan, named)
        return {"size": result["size"], "done_when": done_when, "pieces": plan}

    def instructions(self, brief: Brief) -> str:
        """Return how to plan the task."""
        return compose(self, brief, OPENING, RULES)


def _read_piece(item, number: int, count: int) -> dict | None:
    if type(item) is not dict:
        return None
    piece = {}
    for name in ["title", "task", "doing", "eli5"]:
        piece[name] = text_in(item, name)
        if piece[name] is None:
            return None
    files = texts_in(item, "files")
    after = item.get("after")
    if not piece["task"] or files is None or type(after) is not list:
        return None
    piece["files"] = _inside(files)
    piece["after"] = []
    for other in after:
        if type(other) is not int or not 1 <= other <= count or other == number:
            return None
        if other not in piece["after"]:
            piece["after"].append(other)
    return piece


def _inside(files: list[str]) -> list[str]:
    """Return the paths in their plain form, without those that lead out of the project."""
    result = []
    for file in files:
        if file.startswith(("/", "~")) or ".." in file.split("/"):
            continue
        file = posixpath.normpath(file)
        if file != "." and file not in result:
            result.append(file)
    return result


def _needed(plan: list[dict], number: int) -> set[int]:
    """Return the pieces that must be finished before this one, also by way of others."""
    found = set()
    waiting = list(plan[number - 1]["after"])
    while waiting:
        other = waiting.pop()
        if other not in found:
            found.add(other)
            waiting.extend(plan[other - 1]["after"])
    return found


def _keep_apart(plan: list[dict], named: list[list[str]]) -> None:
    """Let a piece wait for each earlier one that shares a file, unless one waits already."""
    for later in range(2, len(plan) + 1):
        for earlier in range(1, later):
            if not _share(named[earlier - 1], named[later - 1]):
                continue
            if earlier not in _needed(plan, later) and later not in _needed(plan, earlier):
                plan[later - 1]["after"].append(earlier)


def _share(first: list[str], second: list[str]) -> bool:
    """Say whether two pieces name what may be the same file, or a folder with a file of the other."""
    for one in first:
        for other in second:
            if _may_meet(one, other):
                return True
    return False


def _may_meet(one: str, other: str) -> bool:
    first, is_first_outside = _parts(one)
    second, is_second_outside = _parts(other)
    if is_first_outside == is_second_outside:
        return _begins_with(first, second) or _begins_with(second, first)
    if is_second_outside:
        first, second = second, first
    # The first may still lead into the project, whose folder is not known here. So it is taken
    # from each of its folders on.
    for start in range(len(first)):
        if _begins_with(first[start:], second) or _begins_with(second, first[start:]):
            return True
    return second == []


def _parts(file: str) -> tuple[list[str], bool]:
    """Return the names in a path, and whether it starts outside the project's folder."""
    # On a Mac, names that differ only in case, or in how an accent is written, are one file.
    file = unicodedata.normalize("NFC", unicodedata.normalize("NFC", file).casefold())
    parts = []
    for part in posixpath.normpath(file).split("/"):
        if part not in ("", ".", "..", "~"):
            parts.append(part)
    return parts, file.startswith(("/", "~")) or posixpath.normpath(file).startswith("..")


def _begins_with(parts: list[str], start: list[str]) -> bool:
    return parts[: len(start)] == start


register(Orchestrator())
